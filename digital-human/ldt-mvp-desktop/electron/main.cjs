// Electron 主进程 —— 承载 React 应用中心（9 页 SPA）。
//
// 两种运行形态：
//   --dev（或 NODE_ENV=development）
//     加载 vite dev server（默认 5173）。/api 与 /ws 由 vite.config.ts 的 proxy
//     转到后端，所以这里不需要自己反代。vite 没起就顺手拉起来。
//   生产
//     起一个内置 Node 静态服务托管 dist/，并把 /api、/ws 反代到后端。
//     **不用 file://**：SPA 用 BrowserRouter，file:// 下 /room 这类深链直接 404；
//     也不依赖 python -m http.server（打包后机器上没有 python，而且它不会反代）。
//
// 后端（services/api/main.py）没起就自己拉起来——用户不该为了"让她开口"
// 先去开个终端。
const { app, BrowserWindow, shell, dialog } = require('electron')
const path = require('node:path')
const fs = require('node:fs')
const http = require('node:http')
const net = require('node:net')
const { spawn } = require('node:child_process')

const ROOT = path.join(__dirname, '..')
const DIST = path.join(ROOT, 'dist')
const API_ROOT = path.join(ROOT, '..', 'ldt-mvp')

const IS_DEV = process.argv.includes('--dev') || process.env.NODE_ENV === 'development'

// 端口：后端 8766 是全项目约定（start-dev.sh / vite proxy / 契约测试都指它）。
// 曾经这里写死 8000，而 8000 是 main.py 的 argparse 默认值、不是实际使用值——
// 结果壳子连的后端根本没人监听。
const API_PORT = Number(process.env.LDT_API_PORT || 8766)
const VITE_PORT = Number(process.env.LDT_DEV_PORT || 5173)
// 生产模式的静态端口。避开 5173，免得和同机跑着的 vite dev 抢。
const STATIC_PORT = Number(process.env.LDT_FRONTEND_PORT || 5174)

// CosyVoice 的硬依赖 pynini 在 Windows 上没有 pip 轮子，只能从 conda-forge 装，
// 所以"能说话的"解释器通常在 conda 环境里，而 PATH 上的 python 往往裸奔。
const CONDA_ENV = process.env.LDT_CONDA_ENV || 'cosyvoice'
const PROGRAM_DATA = process.env.ProgramData || process.env.PROGRAMDATA || ''
const CONDA_ROOTS = [
  process.env.LDT_CONDA_ROOT,
  process.env.CONDA_ROOT,
  path.join(process.env.USERPROFILE || '', 'miniconda3'),
  path.join(process.env.USERPROFILE || '', 'anaconda3'),
  path.join(process.env.LOCALAPPDATA || '', 'miniconda3'),
  PROGRAM_DATA ? path.join(PROGRAM_DATA, 'miniconda3') : '',
  PROGRAM_DATA ? path.join(PROGRAM_DATA, 'anaconda3') : '',
  PROGRAM_DATA ? path.join(PROGRAM_DATA, 'miniforge3') : '',
].filter(Boolean)

function condaPythons() {
  const hits = []
  for (const root of CONDA_ROOTS) {
    const envPy = path.join(root, 'envs', CONDA_ENV, 'python.exe')
    if (fs.existsSync(envPy)) hits.push(envPy)
    const basePy = path.join(root, 'python.exe')
    if (fs.existsSync(basePy)) hits.push(basePy)
  }
  return hits
}

// 不用裸 'python' 打头：很多机器上它没装 fastapi/numpy，进程起来又立刻退出，
// 端口永远等不到，症状只是页面上一句"驱动通道没连上"，没人告诉你后端没起来。
const PY_CANDIDATES = [
  process.env.LDT_PYTHON,
  ...condaPythons(), 'py', 'python',
].filter(Boolean)

let apiProc = null
let viteProc = null
let staticServer = null

// 端口探测必须**双栈**。
// vite dev server 默认绑 localhost，在 Windows 上解析成 IPv6 的 ::1 并只监听它；
// 写死 127.0.0.1 去连会得到"明明在跑却说没起来"，然后白等 40 秒。
// 后端 uvicorn 绑的是 127.0.0.1，两个方向都试才不会互相误判。
function probe(host, port) {
  return new Promise((resolve) => {
    const sock = net.connect({ port, host })
    sock.once('connect', () => { sock.destroy(); resolve(true) })
    sock.once('error', () => { sock.destroy(); resolve(false) })
  })
}

function portOpen(port) {
  return Promise.all([probe('127.0.0.1', port), probe('::1', port)])
    .then(([v4, v6]) => v4 || v6)
}

function waitForPort(port, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs
  return new Promise((resolve, reject) => {
    const tryOnce = () => {
      portOpen(port).then((open) => {
        if (open) { resolve(); return }
        if (Date.now() > deadline) { reject(new Error('端口 ' + port + ' 等待超时')); return }
        setTimeout(tryOnce, 200)
      })
    }
    tryOnce()
  })
}

// ------------------------------------------------------------------ 后端
async function ensureApiServer() {
  if (await portOpen(API_PORT)) {
    console.log('[api] 已在 ' + API_PORT + ' 运行，直接复用')
    return true
  }
  for (const py of PY_CANDIDATES) {
    if (py.includes('\\') || py.includes('/')) {
      if (!fs.existsSync(py)) continue
    }
    let proc = null
    try {
      proc = spawn(py, ['services/api/main.py', '--port', String(API_PORT)], {
        cwd: API_ROOT, stdio: ['ignore', 'pipe', 'pipe'],
      })
    } catch (_) {
      continue                                     // 解释器不存在，换下一个
    }
    let err = ''
    proc.stderr.on('data', (d) => { err += String(d) })
    const ok = await new Promise((resolve) => {
      proc.on('error', () => resolve(false))       // spawn 失败（ENOENT）
      proc.on('exit', () => resolve(false))        // 起来又挂了（缺依赖）
      waitForPort(API_PORT, 30000).then(() => resolve(true)).catch(() => resolve(false))
    })
    if (ok) {
      apiProc = proc
      console.log('[api] 已用 ' + py + ' 启动于 ' + API_PORT)
      return true
    }
    if (proc.exitCode === null) { try { proc.kill() } catch (_) {} }
    console.warn('[api] ' + py + ' 起不来：' + (err.split('\n').filter(Boolean)[0] || '未知原因'))
  }
  console.warn('[api] 没有可用的 Python 解释器，后端未启动——'
             + '页面会显示"离线/mock"，人声与口型都不可用')
  return false
}

// ------------------------------------------------------------------ dev
async function ensureVite() {
  if (await portOpen(VITE_PORT)) {
    console.log('[vite] 已在 ' + VITE_PORT + ' 运行，直接复用')
    return true
  }
  const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm'
  try {
    viteProc = spawn(npm, ['run', 'dev'], {
      cwd: ROOT, stdio: ['ignore', 'pipe', 'pipe'], shell: process.platform === 'win32',
    })
  } catch (_) {
    return false
  }
  viteProc.stderr.on('data', (d) => console.error('[vite]', String(d).trim()))
  const ok = await waitForPort(VITE_PORT, 40000).then(() => true).catch(() => false)
  if (!ok) {
    console.error('[vite] 40 秒内没起来，请手动在 ldt-mvp-desktop 下执行 npm run dev')
  }
  return ok
}

// ------------------------------------------------------------------ 生产静态服务
const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.map': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.mp3': 'audio/mpeg',
  '.wav': 'audio/wav',
  '.vrm': 'application/octet-stream',
  '.moc3': 'application/octet-stream',
  '.wasm': 'application/wasm',
}

function serveStatic(req, res) {
  const url = new URL(req.url, 'http://127.0.0.1')
  let rel = decodeURIComponent(url.pathname)
  if (rel === '/') rel = '/index.html'
  // 路径穿越防护：解析后必须仍在 DIST 里
  const abs = path.resolve(DIST, '.' + rel)
  const inside = abs === DIST || abs.startsWith(DIST + path.sep)
  if (!inside) { res.writeHead(403); res.end('forbidden'); return }

  fs.stat(abs, (err, st) => {
    if (err || !st.isFile()) {
      // SPA fallback：/room、/memory 这类前端路由没有对应文件，交回 index.html
      const index = path.join(DIST, 'index.html')
      if (!fs.existsSync(index)) {
        res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
        res.end('dist/index.html 不存在，请先 npm run build')
        return
      }
      res.writeHead(200, { 'content-type': MIME['.html'] })
      fs.createReadStream(index).pipe(res)
      return
    }
    res.writeHead(200, {
      'content-type': MIME[path.extname(abs).toLowerCase()] || 'application/octet-stream',
      'content-length': st.size,
      'cache-control': 'no-cache',
    })
    fs.createReadStream(abs).pipe(res)
  })
}

function proxyHttp(req, res) {
  // /api/health → /health（后端没有 /api 前缀，前缀只为走同源代理）
  const target = req.url.replace(/^\/api/, '') || '/'
  const up = http.request({
    host: '127.0.0.1', port: API_PORT, path: target, method: req.method,
    headers: { ...req.headers, host: '127.0.0.1:' + API_PORT },
  }, (r) => {
    res.writeHead(r.statusCode || 502, r.headers)
    r.pipe(res)
  })
  up.on('error', (e) => {
    if (!res.headersSent) res.writeHead(502, { 'content-type': 'text/plain; charset=utf-8' })
    res.end('后端未就绪（' + API_PORT + '）：' + e.message)
  })
  req.pipe(up)
}

function proxyUpgrade(req, socket, head) {
  const up = net.connect(API_PORT, '127.0.0.1', () => {
    const lines = [req.method + ' ' + req.url + ' HTTP/1.1']
    for (let i = 0; i < req.rawHeaders.length; i += 2) {
      lines.push(req.rawHeaders[i] + ': ' + req.rawHeaders[i + 1])
    }
    up.write(lines.join('\r\n') + '\r\n\r\n')
    if (head && head.length) up.write(head)
    up.pipe(socket)
    socket.pipe(up)
  })
  up.on('error', () => { try { socket.destroy() } catch (_) {} })
  socket.on('error', () => { try { up.destroy() } catch (_) {} })
}

function startStaticServer() {
  return new Promise((resolve, reject) => {
    if (!fs.existsSync(path.join(DIST, 'index.html'))) {
      reject(new Error('dist/ 不完整（缺 index.html）——先执行 npm run build'))
      return
    }
    staticServer = http.createServer((req, res) => {
      if (req.url.startsWith('/api')) { proxyHttp(req, res); return }
      serveStatic(req, res)
    })
    staticServer.on('upgrade', (req, socket, head) => {
      if (req.url.startsWith('/ws')) { proxyUpgrade(req, socket, head); return }
      socket.destroy()
    })
    staticServer.on('error', reject)
    staticServer.listen(STATIC_PORT, '127.0.0.1', () => {
      console.log('[web] 静态服务 http://127.0.0.1:' + STATIC_PORT + '（/api 与 /ws 反代到 ' + API_PORT + '）')
      resolve()
    })
  })
}

// ------------------------------------------------------------------ 窗口
let win = null

function createWindow() {
  win = new BrowserWindow({
    width: 1280, height: 860,
    minWidth: 960, minHeight: 640,
    title: 'Digital Human',
    backgroundColor: '#0b0b14',
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  })

  // dev 必须走 localhost 而不是 127.0.0.1：vite 可能只监听 ::1，
  // 硬写 IPv4 会 ERR_CONNECTION_REFUSED（页面全白，控制台一行错）。
  // 生产模式的静态服务是自己绑 127.0.0.1 的，不存在这个问题。
  const host = IS_DEV ? 'localhost' : '127.0.0.1'
  const base = IS_DEV ? VITE_PORT : STATIC_PORT
  win.loadURL('http://' + host + ':' + base + '/')

  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url)
    return { action: 'deny' }
  })

  win.on('closed', () => { win = null })
}

app.whenReady().then(async () => {
  const apiOk = await ensureApiServer()

  if (IS_DEV) {
    const viteOk = await ensureVite()
    if (!viteOk) {
      dialog.showErrorBox('前端没起来',
        'vite dev server 未能在 ' + VITE_PORT + ' 就绪。\n'
        + '请在 ldt-mvp-desktop 下执行 npm install && npm run dev 后重试。')
    }
  } else {
    try {
      await startStaticServer()
    } catch (e) {
      dialog.showErrorBox('前端构建产物不可用', e.message)
      app.quit()
      return
    }
  }

  if (!apiOk) {
    console.warn('[api] 后端未启动，界面会停在离线状态')
  }
  createWindow()
})

const killAll = () => {
  for (const p of [apiProc, viteProc]) {
    if (p && !p.killed) { try { p.kill() } catch (_) {} }
  }
  if (staticServer) { try { staticServer.close() } catch (_) {} }
}

app.on('before-quit', killAll)

app.on('window-all-closed', () => {
  killAll()
  if (process.platform !== 'darwin') app.quit()
})

app.on('activate', () => {
  if (BrowserWindow.getAllWindows().length === 0) createWindow()
})
