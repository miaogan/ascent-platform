import type {
  LedgerFingerprint,
  PersonaSixSections,
  PersonaVersion,
} from './types'

export const PERSONA_SECTIONS = [
  { key: 'identity', label: '身份', anchor: 'identity' },
  { key: 'voice', label: '表达', anchor: 'voice' },
  { key: 'values', label: '价值观', anchor: 'values' },
  { key: 'boundaries', label: '边界', anchor: 'boundaries' },
  { key: 'memory_policy', label: '记忆策略', anchor: 'memory-policy' },
  { key: 'profiles', label: '公开/私密规则', anchor: 'profiles' },
] as const

export interface SectionChange {
  key: string
  label: string
  anchor: string
  count: number
  changed: boolean
}

function stable(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stable)
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, item]) => [key, stable(item)]),
    )
  }
  return value
}

export function serializeSections(sections: PersonaSixSections): string {
  const ordered: Record<string, unknown> = {}
  for (const section of PERSONA_SECTIONS) {
    ordered[section.key] = sections[section.key] ?? null
  }
  for (const key of Object.keys(sections).sort()) {
    if (!(key in ordered)) ordered[key] = sections[key]
  }
  return JSON.stringify(stable(ordered), null, 2)
}

function leafCount(before: unknown, after: unknown): number {
  if (JSON.stringify(before) === JSON.stringify(after)) return 0
  if (
    before && after
    && typeof before === 'object' && typeof after === 'object'
    && !Array.isArray(before) && !Array.isArray(after)
  ) {
    const keys = new Set([
      ...Object.keys(before as Record<string, unknown>),
      ...Object.keys(after as Record<string, unknown>),
    ])
    let count = 0
    for (const key of keys) {
      count += leafCount(
        (before as Record<string, unknown>)[key],
        (after as Record<string, unknown>)[key],
      )
    }
    if (count) return count
  }
  if (Array.isArray(before) || Array.isArray(after)) {
    const a = Array.isArray(before) ? before : []
    const b = Array.isArray(after) ? after : []
    return Math.max(1, a.length + b.length)
  }
  return 1
}

export function sectionChanges(
  before: PersonaSixSections | null,
  after: PersonaSixSections,
): SectionChange[] {
  return PERSONA_SECTIONS.map((section) => {
    const count = leafCount(before?.[section.key], after[section.key])
    return { ...section, count, changed: count > 0 }
  })
}

function yamlTopLevelSections(text: string): Record<string, string[]> {
  const sections: Record<string, string[]> = {}
  let current = ''
  for (const line of text.split('\n')) {
    if (/^[A-Za-z_][A-Za-z0-9_]*:\s*(?:.*)?$/.test(line)) {
      current = line.slice(0, line.indexOf(':'))
      sections[current] = [line]
    } else if (current) {
      sections[current].push(line)
    }
  }
  return sections
}

export function sectionChangesFromYaml(
  beforeYaml: string,
  afterYaml: string,
): SectionChange[] {
  const before = yamlTopLevelSections(beforeYaml)
  const after = yamlTopLevelSections(afterYaml)
  return PERSONA_SECTIONS.map((section) => {
    const a = before[section.key] || []
    const b = after[section.key] || []
    if (a.join('\n') === b.join('\n')) {
      return { ...section, count: 0, changed: false }
    }
    const beforeLines = new Set(a)
    const afterLines = new Set(b)
    const removed = a.filter((line) => !afterLines.has(line)).length
    const added = b.filter((line) => !beforeLines.has(line)).length
    return {
      ...section,
      count: Math.max(1, removed + added),
      changed: true,
    }
  })
}

interface Op {
  kind: ' ' | '-' | '+'
  text: string
}

export function unifiedDiff(
  beforeText: string,
  afterText: string,
  beforeLabel = 'previous',
  afterLabel = 'selected',
): string {
  const before = beforeText.split('\n')
  const after = afterText.split('\n')
  const rows = before.length
  const cols = after.length
  if (rows * cols > 2_000_000) {
    return [
      `--- ${beforeLabel}`,
      `+++ ${afterLabel}`,
      ...before.map((text) => `-${text}`),
      ...after.map((text) => `+${text}`),
    ].join('\n')
  }
  const table = Array.from({ length: rows + 1 }, () => new Uint16Array(cols + 1))
  for (let i = rows - 1; i >= 0; i -= 1) {
    for (let j = cols - 1; j >= 0; j -= 1) {
      table[i][j] = before[i] === after[j]
        ? table[i + 1][j + 1] + 1
        : Math.max(table[i + 1][j], table[i][j + 1])
    }
  }
  const ops: Op[] = []
  let i = 0
  let j = 0
  while (i < rows && j < cols) {
    if (before[i] === after[j]) {
      ops.push({ kind: ' ', text: before[i] })
      i += 1
      j += 1
    } else if (table[i + 1][j] >= table[i][j + 1]) {
      ops.push({ kind: '-', text: before[i] })
      i += 1
    } else {
      ops.push({ kind: '+', text: after[j] })
      j += 1
    }
  }
  while (i < rows) ops.push({ kind: '-', text: before[i++] })
  while (j < cols) ops.push({ kind: '+', text: after[j++] })
  return [
    `--- ${beforeLabel}`,
    `+++ ${afterLabel}`,
    ...ops.map((op) => `${op.kind}${op.text}`),
  ].join('\n')
}

export function versionDiff(
  selected: PersonaVersion,
  base: PersonaVersion | null,
): string {
  if (!base && selected.base_version_id) return ''
  if (!base) return `--- baseline\n+++ version ${selected.version_no}\n${serializeSections(selected.six_sections).split('\n').map((line) => `+${line}`).join('\n')}`
  return unifiedDiff(
    serializeSections(base.six_sections),
    serializeSections(selected.six_sections),
    `version ${base.version_no}`,
    `version ${selected.version_no}`,
  )
}

export function ledgerFingerprint(versions: PersonaVersion[]): LedgerFingerprint {
  const latest = versions[0] ?? null
  return {
    count: versions.length,
    latestId: latest?.version_id ?? '',
    latestNo: latest?.version_no ?? 0,
    latestSha: latest?.sha256 ?? '',
  }
}

export function sameLedgerFingerprint(
  before: LedgerFingerprint,
  versions: PersonaVersion[],
): boolean {
  const after = ledgerFingerprint(versions)
  return (
    before.count === after.count
    && before.latestId === after.latestId
    && before.latestNo === after.latestNo
    && before.latestSha === after.latestSha
  )
}
