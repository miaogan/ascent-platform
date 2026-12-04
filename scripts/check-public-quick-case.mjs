#!/usr/bin/env node
/** Drive /demo in headless Chromium and verify the real Kokoro audio loop. */

import { spawn } from 'node:child_process'
import { existsSync, rmSync, mkdtempSync } from 'node:fs'
import { createServer } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const pageUrl = process.env.QUICK_CASE_URL || 'http://127.0.0.1:4173/demo'
const timeoutMs = Number(process.env.QUICK_CASE_TIMEOUT_MS || '30000')

function browserPath() {
  if (process.env.BROWSER_PATH) return process.env.BROWSER_PATH
  const candidates = process.platform === 'win32'
    ? [
        'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
        'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
        'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
        'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
      ]
    : process.platform === 'darwin'
      ? [
          '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
          '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
        ]
      : ['/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser']
  return candidates.find(existsSync)
}

async function freePort() {
  const server = createServer()
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const port = server.address().port
  await new Promise(resolve => server.close(resolve))
  return port
}

async function waitForJson(url, deadline) {
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url)
      if (response.ok) return await response.json()
    } catch {
      // Chromium needs a moment to open its DevTools endpoint.
    }
    await new Promise(resolve => setTimeout(resolve, 150))
  }
  throw new Error(`timed out waiting for ${url}`)
}

async function connect(webSocketDebuggerUrl) {
  const socket = new WebSocket(webSocketDebuggerUrl)
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true })
    socket.addEventListener('error', reject, { once: true })
  })
  let nextId = 1
  const pending = new Map()
  socket.addEventListener('message', event => {
    const message = JSON.parse(event.data)
    if (!message.id) return
    const waiter = pending.get(message.id)
    if (!waiter) return
    pending.delete(message.id)
    if (message.error) waiter.reject(new Error(JSON.stringify(message.error)))
    else waiter.resolve(message.result)
  })
  return {
    socket,
    send(method, params = {}) {
      const id = nextId++
      return new Promise((resolve, reject) => {
        pending.set(id, { resolve, reject })
        socket.send(JSON.stringify({ id, method, params }))
      })
    },
  }
}

async function evaluate(client, expression) {
  const result = await client.send('Runtime.evaluate', {
    expression,
    awaitPromise: true,
    returnByValue: true,
    userGesture: true,
  })
  if (result.exceptionDetails) {
    throw new Error(result.exceptionDetails.text || 'browser evaluation failed')
  }
  return result.result.value
}

async function main() {
  const executable = browserPath()
  if (!executable) {
    throw new Error('Chromium browser not found; set BROWSER_PATH')
  }
  const port = await freePort()
  const profile = mkdtempSync(join(tmpdir(), 'ascent-quick-case-'))
  const browser = spawn(executable, [
    '--headless=new',
    '--disable-gpu',
    '--no-sandbox',
    '--log-level=3',
    '--autoplay-policy=no-user-gesture-required',
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    'about:blank',
  ], { stdio: 'ignore', windowsHide: true })

  let client
  try {
    const deadline = Date.now() + timeoutMs
    await waitForJson(`http://127.0.0.1:${port}/json/version`, deadline)
    const targetResponse = await fetch(
      `http://127.0.0.1:${port}/json/new?${encodeURIComponent(pageUrl)}`,
      { method: 'PUT' },
    )
    if (!targetResponse.ok) {
      throw new Error(`could not open browser target: HTTP ${targetResponse.status}`)
    }
    const target = await targetResponse.json()
    client = await connect(target.webSocketDebuggerUrl)
    await client.send('Runtime.enable')

    let snapshot
    while (Date.now() < deadline) {
      snapshot = await evaluate(client, `(() => ({
        ready: document.readyState,
        page: Boolean(document.querySelector('.quick-case-page')),
        runtime: document.querySelector('.quick-runtime-state')?.innerText || '',
        error: document.querySelector('.quick-error')?.innerText || ''
      }))()`)
      if (snapshot.page && !snapshot.runtime.includes('检查自托管 TTS 与设备能力')) break
      await new Promise(resolve => setTimeout(resolve, 200))
    }
    if (!snapshot?.page || snapshot.error) {
      throw new Error(`quick-case page failed to initialize: ${JSON.stringify(snapshot)}`)
    }

    const initial = await evaluate(client, `(() => {
      window.__speechFallbackCalled = false;
      if (window.speechSynthesis) {
        window.speechSynthesis.speak = () => { window.__speechFallbackCalled = true; };
      }
      const input = document.querySelector('#quick-case-input');
      const form = document.querySelector('form.quick-input-row');
      const setter = Object.getOwnPropertyDescriptor(
        HTMLInputElement.prototype, 'value'
      ).set;
      setter.call(input, '你好');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      form.requestSubmit();
      return {
        lines: document.querySelectorAll('.quick-line').length,
        runtime: document.querySelector('.quick-runtime-state')?.innerText || ''
      };
    })()`)

    let sawMouthOpen = false
    let final
    while (Date.now() < deadline) {
      final = await evaluate(client, `(() => ({
        lines: document.querySelectorAll('.quick-line').length,
        caption: document.querySelector('.quick-stage-caption')?.innerText || '',
        runtime: document.querySelector('.quick-runtime-state')?.innerText || '',
        error: document.querySelector('.quick-error')?.innerText || '',
        fallbackCalled: window.__speechFallbackCalled
      }))()`)
      sawMouthOpen ||= final.caption.includes('口型开')
      if (
        final.runtime.includes('文本、语音与表情链路完成')
        || final.runtime.includes('语音运行时不可用')
        || final.error
      ) break
      await new Promise(resolve => setTimeout(resolve, 100))
    }

    const result = {
      ok: final?.lines >= initial.lines + 2
        && sawMouthOpen
        && final.runtime.includes('文本、语音与表情链路完成')
        && !final.error
        && final.fallbackCalled === false,
      page_url: pageUrl,
      initial,
      final,
      saw_mouth_open: sawMouthOpen,
    }
    console.log(JSON.stringify(result, null, 2))
    if (!result.ok) process.exitCode = 1
  } finally {
    client?.socket.close()
    browser.kill()
    await new Promise(resolve => setTimeout(resolve, 250))
    rmSync(profile, { recursive: true, force: true })
  }
}

main().catch(error => {
  console.error(error.stack || error.message)
  process.exitCode = 1
})
