#!/usr/bin/env node
// 按需拉取 Live2D 官方示例模型与 Cubism Core。
//
// 仓库不分发这些文件（模型受 Live2D Sample Data Terms 约束，Core 是专有运行时），
// 所以 clone 之后需要本地补齐才能看到舞台。来源与期望哈希记录在
// live2d-sample-sources.json，脚本逐个校验，不匹配就失败退出。
//
// 用法：
//   node scripts/fetch-live2d-sample.mjs                # 拉取全部缺失项
//   node scripts/fetch-live2d-sample.mjs --model hiyori # 只拉模型
//   node scripts/fetch-live2d-sample.mjs --core         # 只拉 Cubism Core
//   node scripts/fetch-live2d-sample.mjs --force        # 已存在也重新拉取
//   node scripts/fetch-live2d-sample.mjs --check        # 只校验，不下载

import { createHash } from 'node:crypto'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const FRONTEND = resolve(HERE, '..')
const MANIFEST = join(FRONTEND, 'live2d-sample-sources.json')

const args = new Set(process.argv.slice(2))
const force = args.has('--force')
const checkOnly = args.has('--check')
const wantCore = args.has('--core') || args.has('--all')
const modelArg = process.argv.find((a) => a.startsWith('--model='))
const onlyModel = modelArg ? modelArg.split('=')[1] : null
const wantModels = args.has('--all') || Boolean(onlyModel)

function sha256(buf) {
  return createHash('sha256').update(buf).digest('hex')
}

async function fetchBuffer(url) {
  const res = await fetch(url, { redirect: 'follow' })
  if (!res.ok) throw new Error(`HTTP ${res.status} ${res.statusText}`)
  return Buffer.from(await res.arrayBuffer())
}

/**
 * 把一个文件同步到目标路径。
 * 已存在且哈希匹配时跳过；缺失或哈希不符时下载并校验。
 * 返回 'skip' | 'fetch' | 'bad'，bad 表示远端内容与清单不一致。
 */
async function syncOne({ label, url, dest, wantSha, wantBytes, verify }) {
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
 * 生成本地许可声明文件。
 *
 * 这个文件不在上游仓库里，是本地生成的：模型被拉下来之后，必须有一份随模型同目录
 * 的声明说明来源与条款，否则本地使用就缺少署名。内容与哈希都固定在清单里。
 */
async function writeLocalNotice(base, notice) {
  const dest = join(base, notice.file)
  const buf = Buffer.from(notice.content, 'utf8')
  const got = sha256(buf)
  if (got !== notice.sha256) {
    return {
      status: 'bad',
      label: `notice/${notice.file}`,
      detail: `清单内容哈希不自洽\n    期望 ${notice.sha256}\n    实际 ${got}`,
    }
  }
  if (existsSync(dest) && !force) {
    const current = await readFile(dest)
    if (sha256(current) === notice.sha256) return { status: 'skip', label: `notice/${notice.file}` }
  }
  if (checkOnly) {
    return { status: existsSync(dest) ? 'bad' : 'missing', label: `notice/${notice.file}` }
  }
  await mkdir(dirname(dest), { recursive: true })
  await writeFile(dest, buf)
  return { status: 'fetch', label: `notice/${notice.file}` }
}

async function syncModel(key, model) {
  const base = join(FRONTEND, model.dest)
  const results = []
  for (const f of model.files) {
    if (!f.sha256) {
      results.push({ status: 'bad', label: `${key}/${f.path}`, detail: '清单缺少哈希' })
      continue
    }
    try {
      results.push(
        await syncOne({
          label: `${key}/${f.path}`,
          url: `${model.base_url}/${f.path}`,
          dest: join(base, f.path),
          wantSha: f.sha256,
          wantBytes: f.bytes,
        }),
      )
    } catch (error) {
      results.push({ status: 'bad', label: `${key}/${f.path}`, detail: String(error.message || error) })
    }
  }
  if (model.local_notice) {
    try {
      results.push(await writeLocalNotice(base, model.local_notice))
    } catch (error) {
      results.push({
        status: 'bad',
        label: `notice/${model.local_notice.file}`,
        detail: String(error.message || error),
      })
    }
  }
  return results
}

async function syncRuntime(key, runtime) {
  try {
    return [
      await syncOne({
        label: key,
        url: runtime.url,
        dest: join(FRONTEND, runtime.dest),
        wantSha: runtime.sha256,
        wantBytes: runtime.bytes,
      }),
    ]
  } catch (error) {
    return [{ status: 'bad', label: key, detail: String(error.message || error) }]
  }
}

async function main() {
  const manifest = JSON.parse(await readFile(MANIFEST, 'utf8'))
  const results = []

  const models = manifest.models || {}
  for (const [key, model] of Object.entries(models)) {
    if (onlyModel && onlyModel !== key) continue
    if (!wantModels) continue
    console.log(`模型 ${key}：${model.title}`)
    results.push(...(await syncModel(key, model)))
  }

  if (wantCore) {
    for (const [key, runtime] of Object.entries(manifest.runtimes || {})) {
      console.log(`运行时 ${key}：${runtime.title}`)
      results.push(...(await syncRuntime(key, runtime)))
    }
  }

  if (!results.length) {
    console.error('没有选中任何项目。用 --model=<key>、--core 或 --all。')
    return 2
  }

  const fetched = results.filter((r) => r.status === 'fetch')
  const skipped = results.filter((r) => r.status === 'skip')
  const bad = results.filter((r) => r.status === 'bad' || r.status === 'missing')

  for (const r of results) {
    const mark = { fetch: '+', skip: '=', bad: 'x', missing: 'x' }[r.status]
    console.log(`  ${mark} ${r.label}${r.detail ? `\n    ${r.detail}` : ''}`)
  }

  console.log(
    `\n拉取 ${fetched.length} 个，跳过 ${skipped.length} 个（已是预期内容），问题 ${bad.length} 个。`,
  )

  if (bad.length) {
    console.error('\n有文件未通过校验，未写入不匹配的内容。')
    return 1
  }

  if (fetched.length || skipped.length) {
    const model = Object.values(models)[0]
    console.log('\n模型与运行时的许可：')
    if (model) {
      console.log(`  模型：${model.license}`)
      console.log(`  署名：${model.attribution}`)
      console.log(`  ${model.notice}`)
    }
    for (const runtime of Object.values(manifest.runtimes || {})) {
      console.log(`  ${runtime.title}：${runtime.license} — ${runtime.notice}`)
    }
    console.log('\n这些文件已被 .gitignore 排除，不会进入公开树。')
  }
  return 0
}

main().then(
  (code) => process.exit(code),
  (error) => {
    console.error(`拉取失败：${error.message || error}`)
    process.exit(1)
  },
)
