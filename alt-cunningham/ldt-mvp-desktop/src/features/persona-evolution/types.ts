export type PersonaProfile = 'private' | 'public'
export type VersionStatus = 'baseline' | 'published' | 'rollback' | string
export type DraftStatus = 'draft' | 'published' | 'stale' | string

export interface EvolutionScope {
  tenant_id: string
  account_id: string
  persona_id: string
  team_id: string
  profile: PersonaProfile
  shareable: boolean
}

export interface ScopeSelection {
  persona_id: string
  team_id: string
  profile: PersonaProfile
  shareable: boolean
}

export interface PersonaSixSections {
  identity?: Record<string, unknown>
  voice?: Record<string, unknown>
  values?: unknown[]
  boundaries?: Record<string, unknown>
  memory_policy?: Record<string, unknown>
  profiles?: Record<string, unknown>
  appearance?: Record<string, unknown>
  [key: string]: unknown
}

export interface EvidenceSource {
  kind?: string
  material_id?: string
  title?: string
  task_id?: string
  chunk_id?: string
  file_name?: string
  retrieval_score?: number
  [key: string]: unknown
}

export interface EvolutionEvidenceItem {
  evidence_id: string
  category?: string
  statement?: string
  quote?: string
  confidence?: number
  source?: EvidenceSource
  [key: string]: unknown
}

export interface CoreMemory {
  subject?: string
  predicate?: string
  object?: string
  confidence?: number
  evidence_ids?: string[]
  [key: string]: unknown
}

export interface RollbackPoint {
  snapshot_id?: string
  previous_version_id?: string
  previous_yaml?: string
  restored_version_id?: string
  [key: string]: unknown
}

export interface PersonaVersion {
  schema_version?: number
  version_id: string
  version_no: number
  status: VersionStatus
  scope: EvolutionScope
  six_sections: PersonaSixSections
  source_evidence: EvolutionEvidenceItem[]
  core_memories: CoreMemory[]
  self_narrative: string
  retrieval_permissions?: Record<string, unknown>
  privacy_boundaries?: Record<string, unknown>
  base_version_id?: string
  rollback_point?: RollbackPoint
  diff?: string
  created_at: number
  created_by: string
  sha256?: string
  restored_version_id?: string
}

export interface PersonaDraft {
  draft_id: string
  scope: EvolutionScope
  evidence_id?: string
  reflection_id?: string
  status: DraftStatus
  base_sha256?: string
  old_yaml?: string
  new_yaml?: string
  six_sections: PersonaSixSections
  diff: string
  source_evidence: EvolutionEvidenceItem[]
  core_memories: CoreMemory[]
  self_narrative: string
  retrieval_permissions?: Record<string, unknown>
  privacy_boundaries?: Record<string, unknown>
  created_at: number
  created_by: string
  published_version_id?: string
  published_at?: number
}

export interface EvolutionEvidence {
  evidence_id: string
  scope: EvolutionScope
  material_id: string
  categories: string[]
  status: 'ready' | 'empty' | string
  items: EvolutionEvidenceItem[]
  created_at: number
}

export interface VersionListResponse {
  versions: PersonaVersion[]
  count: number
}

export interface DraftListResponse {
  drafts: PersonaDraft[]
  count: number
}

export interface PublishResponse {
  ok: boolean
  draft_id: string
  version: PersonaVersion
  snapshot: Record<string, unknown>
  memory: Record<string, unknown>
}

export interface RollbackResponse {
  ok: boolean
  restored_version_id: string
  version: PersonaVersion
  snapshot: Record<string, unknown>
}

export type LoadStatus = 'idle' | 'loading' | 'refreshing' | 'ready' | 'error'

export interface ModuleState<T> {
  data: T
  status: LoadStatus
  error: string | null
  stale: boolean
  requestKey: string
}

export type SelectedItem =
  | { kind: 'version'; id: string }
  | { kind: 'draft'; id: string }
  | null

export interface LedgerFingerprint {
  count: number
  latestId: string
  latestNo: number
  latestSha: string
}

export interface UnknownOperation {
  action: 'publish' | 'rollback'
  targetId: string
  note: string
  startedAt: number
  beforeVersionIds: string[]
  message: string
}
