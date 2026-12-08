import { describe, expect, it } from 'vitest'

import {
  ledgerFingerprint,
  sameLedgerFingerprint,
  sectionChanges,
  sectionChangesFromYaml,
  unifiedDiff,
  versionDiff,
} from './diff'
import type { PersonaVersion } from './types'

function version(overrides: Partial<PersonaVersion> = {}): PersonaVersion {
  return {
    version_id: 'ver-1',
    version_no: 1,
    status: 'baseline',
    scope: {
      tenant_id: 'tenant',
      account_id: 'admin',
      persona_id: 'alt',
      team_id: '_default',
      profile: 'private',
      shareable: false,
    },
    six_sections: {
      identity: { name: 'Alt', self_description: 'Before' },
      voice: { base_tone: 'calm' },
      values: ['honesty'],
      boundaries: { never_claim_human: true },
      memory_policy: { remember: [] },
      profiles: { private: { openness: 0.5 } },
    },
    source_evidence: [],
    core_memories: [],
    self_narrative: '',
    created_at: 1,
    created_by: 'admin',
    sha256: 'abc',
    ...overrides,
  }
}

describe('persona diff helpers', () => {
  it('counts changed persona sections and produces a client-side unified diff', () => {
    const before = version()
    const after = version({
      version_id: 'ver-2',
      version_no: 2,
      status: 'published',
      base_version_id: 'ver-1',
      six_sections: {
        ...before.six_sections,
        identity: { name: 'Alt', self_description: 'After' },
      },
    })
    const changes = sectionChanges(before.six_sections, after.six_sections)
    expect(changes.find((item) => item.key === 'identity')?.changed).toBe(true)
    expect(changes.find((item) => item.key === 'voice')?.changed).toBe(false)
    const diff = versionDiff(after, before)
    expect(diff).toContain('-    "self_description": "Before"')
    expect(diff).toContain('+    "self_description": "After"')
  })

  it('uses the manifest to detect a changed ledger', () => {
    const first = ledgerFingerprint([version()])
    expect(sameLedgerFingerprint(first, [version()])).toBe(true)
    expect(sameLedgerFingerprint(first, [
      version({ version_id: 'ver-2', version_no: 2, status: 'rollback' }),
    ])).toBe(false)
  })

  it('derives draft section counts without flattening all six sections as changed', () => {
    const before = 'identity:\n  name: Alt\nvoice:\n  base_tone: calm\nvalues:\n- honesty\n'
    const after = 'identity:\n  name: Alt\nvoice:\n  base_tone: direct\nvalues:\n- honesty\n'
    const changes = sectionChangesFromYaml(before, after)
    expect(changes.find((item) => item.key === 'identity')?.changed).toBe(false)
    expect(changes.find((item) => item.key === 'voice')?.changed).toBe(true)
    expect(unifiedDiff('a\nb', 'a\nc')).toContain('+c')
  })
})
