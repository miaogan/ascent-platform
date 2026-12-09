#!/usr/bin/env node
// 拉取鲸鱼娘（DS 鲸鱼娘 / c_0120）Live2D 模型到本地，并写好直播间舞台配置。
//
// 仓库不分发这套素材：它是 CC BY-NC-SA 4.0（署名 + 非商业性使用 + 相同方式共享），
// 权利人是上善无形、ZipZipPipe、氵六青三位。商业使用需分别取得他们的授权。
// 所以脚本不会静默下载——必须先看到条款并明确确认，然后才逐个校验 sha256 落盘。
//
// 用法：
//   node scripts/fetch-whale-girl.mjs                   # 展示条款，交互确认后拉取
//   node scripts/fetch-whale-girl.mjs --accept-license  # 非交互（CI / 脚本）
//   node scripts/fetch-whale-girl.mjs --check           # 只校验本地文件，不下载不写配置
//   node scripts/fetch-whale-girl.mjs --force           # 已存在也重新拉取
//   node scripts/fetch-whale-girl.mjs --no-env          # 只拉模型，不改 .env.local

import { createHash } from 'node:crypto'
import { createInterface } from 'node:readline/promises'
import { existsSync } from 'node:fs'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const FRONTEND = resolve(HERE, '..')
const MANIFEST = join(FRONTEND, 'whale-girl-sources.json')
const ENV_FILE = join(FRONTEND, '.env.local')
const CORE_FILE = join(FRONTEND, 'public/vendor/live2dcubismcore.min.js')

const argv = process.argv.slice(2)
const args = new Set(argv)
const force = args.has('--force')
const checkOnly = args.has('--check')
const acceptLicense = args.has('--accept-license')
const skipEnv = args.has('--no-env')

function sha256(buf) {
  return createHash('sha256').update(buf).digest('hex')
}

async function fetchBuffer(url) {
  const res = await fetch(url, { redirect: 'follow' })
  if (!res.ok) throw new Error(`HTTP ${res.status} ${res.statusText}`)
  return Buffer.from(await res.arrayBuffer())
}

function printTerms(model) {
  const line = '─'.repeat(72)
  console.log(line)
  console.log(`即将拉取：${model.title}`)
  console.log(line)
  console.log(`来源    ${model.source.repository}`)
  console.log(`revision ${model.source.revision}`)
  console.log(`目录    ${model.source.path}`)
  console.log(`许可    ${model.license}`)
  console.log(`权利人  ${model.creator}`)
  console.log('')
  console.log('这套素材不是本仓库的一部分，使用它意味着你接受以下条款：')
  console.log('  · 署名 —— 必须保留原作者署名，并说明是否做过修改')
  console.log('  · 非商业性使用 —— 不得用于商业目的')
  console.log('  · 相同方式共享 —— 改编作品必须同样以 CC BY-NC-SA 4.0 发布')
  console.log('')
  console.log('需要特别注意：')
  console.log('  · 付费内容、带货变现、周边售卖等商业用途，需分别取得三位权利人授权')
  console.log('  · Live2D 作者的转载授权不能覆盖角色形象原作设定的 NC / SA 条件')
  console.log('  · 不得声称是自己画的，也不得抹掉署名')
  console.log('')
  console.log(`条款全文：${model.terms[0]}`)
  console.log(`上游声明：${model.terms[1]}`)
  console.log(line)
}

/** 交互确认。非 TTY（CI、管道）下拒绝，避免脚本静默接受一份受限许可。 */
async function confirmTerms() {
  if (acceptLicense) return true
  if (!process.stdin.isTTY) {
    console.error(
      '当前不是交互终端，无法展示条款并取得确认。\n' +
        '请先阅读 docs/licensing.md 的「鲸鱼娘」一节，确认无误后用 --accept-license 重跑。',
    )
    return false
  }
  const rl = createInterface({ input: process.stdin, output: process.stdout })
  try {
    const answer = await rl.question('我已阅读并接受上述 CC BY-NC-SA 4.0 条款（输入 yes 继续）：')
    return answer.trim().toLowerCase() === 'yes'
  } finally {
    rl.close()
  }
}

/**
 * 同步一个文件。已存在且哈希匹配时跳过；缺失或哈希不符时下载并校验。
 * 返回 'skip' | 'fetch' | 'bad' | 'missing'，bad 表示远端内容与清单不一致。
 */
async function syncOne({ label, url, dest, wantSha, wantBytes }) {
  const present = existsSync(dest)
  if (present && !force) {
    const buf = await readFile(dest)
    if (sha256(buf) === wantSha) return { status: 'skip', label }
    console.warn(`  ! ${label} 本地哈希与清单不符，重新拉取`)
  }
  if (checkOnly) {
    return { status: present ? 'bad' : 'missing', label }
  }
  const buf = await fetchBuffer(url)
  const got = sha256(buf)
  if (got !== wantSha) {
    return {
      status: 'bad',
      label,
      detail: `哈希不匹配\n    期望 ${wantSha}\n    实际 ${got}`,
    }
  }
  if (wantBytes !== undefined && buf.length !== wantBytes) {
    return {
      status: 'bad',
      label,
      detail: `大小不匹配（期望 ${wantBytes}，实际 ${buf.length}）`,
    }
  }
  await mkdir(dirname(dest), { recursive: true })
  await writeFile(dest, buf)
  return { status: 'fetch', label }
}

/**
 * 写 .env.local：只接管本脚本管理的三个键，其余键原样保留。
 * 目标是「clone 之后一条命令就能看到舞台」，不覆盖用户自己的配置。
 */
async function writeEnv(stage) {
  const managed = {
    VITE_LDT_PROFILE: 'local',
    VITE_ROOM_MODEL_URL: stage.url,
    VITE_ROOM_EMOTION_MAP: JSON.stringify(stage.emotions),
  }

  let existing = ''
  if (existsSync(ENV_FILE)) existing = await readFile(ENV_FILE, 'utf8')

  const lines = existing.length ? existing.replace(/\r\n/g, '\n').split('\n') : []
  const kept = lines.filter((line) => {
    const key = line.split('=')[0].trim()
    return !(key in managed)
  })
  while (kept.length && kept[kept.length - 1].trim() === '') kept.pop()

  const managedLines = Object.entries(managed).map(([key, value]) => {
    // dotenv 会剥掉外层引号；JSON 里的双引号必须原样保留，所以用单引号包裹。
    return /[\s"'{}]/.test(value) ? `${key}='${value}'` : `${key}=${value}`
  })

  const banner = [
    '# 由 scripts/fetch-whale-girl.mjs 写入：鲸鱼娘舞台配置。',
    '# 模型素材为 CC BY-NC-SA 4.0，仅限本地非商业使用；删掉这几行即可恢复默认舞台。',
  ]

  const content = [...banner, ...managedLines, ...(kept.length ? ['', ...kept] : [])]
  await writeFile(ENV_FILE, content.join('\n') + '\n', 'utf8')
  return managed
}

async function main() {
  const manifest = JSON.parse(await readFile(MANIFEST, 'utf8'))
  const model = manifest.model
  const stage = manifest.stage
  const base = join(FRONTEND, model.dest)

  if (!checkOnly) {
    printTerms(model)
    if (!(await confirmTerms())) {
      console.error('未确认许可条款，已取消，未下载任何文件。')
      return 1
    }
    console.log('')
  }

  const results = []
  for (const f of model.files) {
    if (!f.sha256) {
      results.push({ status: 'bad', label: f.path, detail: '清单缺少哈希' })
      continue
    }
    try {
      results.push(
        await syncOne({
          label: f.path,
          url: `${model.base_url}/${f.path}`,
          dest: join(base, f.path),
          wantSha: f.sha256,
          wantBytes: f.bytes,
        }),
      )
    } catch (error) {
      results.push({ status: 'bad', label: f.path, detail: String(error.message || error) })
    }
  }

  for (const r of results) {
    const mark = { fetch: '+', skip: '=', bad: 'x', missing: 'x' }[r.status]
    console.log(`  ${mark} ${r.label}${r.detail ? `\n    ${r.detail}` : ''}`)
  }

  const fetched = results.filter((r) => r.status === 'fetch')
  const skipped = results.filter((r) => r.status === 'skip')
  const bad = results.filter((r) => r.status === 'bad' || r.status === 'missing')

  console.log(
    `\n拉取 ${fetched.length} 个，跳过 ${skipped.length} 个（已是预期内容），问题 ${bad.length} 个。`,
  )

  if (bad.length) {
    console.error('\n有文件未通过校验，未写入不匹配的内容；.env.local 未改动。')
    return 1
  }

  if (checkOnly) {
    console.log('\n校验通过：本地模型与清单一致。')
    return 0
  }

  if (skipEnv) {
    console.log('\n已跳过 .env.local（--no-env）。')
  } else {
    await writeEnv(stage)
    console.log(`\n已写入 ${ENV_FILE}：`)
    console.log(`  VITE_LDT_PROFILE=local`)
    console.log(`  VITE_ROOM_MODEL_URL=${stage.url}`)
    console.log(`  VITE_ROOM_EMOTION_MAP=${JSON.stringify(stage.emotions)}`)
  }

  console.log(`\n模型落盘位置：${base}（已被 .gitignore 排除，不会进入公开树）`)
  console.log(`署名：${model.attribution}`)

  if (!existsSync(CORE_FILE)) {
    console.log('')
    console.log('还缺 Cubism Core 运行时（Live2D 专有软件，仓库同样不分发）：')
    console.log('  npm run fetch:live2d -- --core')
  }

  console.log('\n下一步：npm run dev，然后打开 /room。')
  return 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error(`拉取失败：${error.message || error}`)
    process.exit(1)
  },
)
