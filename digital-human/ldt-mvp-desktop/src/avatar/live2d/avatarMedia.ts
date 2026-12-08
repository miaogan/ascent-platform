export interface VoiceModelBinding {
  model_id: string
  account_id?: string | null
  project_id?: string | null
  persona_id?: string | null
  state: string
  train_meta?: {
    voice_profile_id?: string
    voice_model_version_id?: string
    reference_asset_id?: string
  } | null
}

export interface AvatarMediaBinding {
  voice_profile_id: string
  voice_model_version_id: string
  reference_asset_id: string
  account_id?: string
  project_id?: string
  source_model_id: string
}

export interface AvatarMediaPayload extends AvatarMediaBinding {
  text: string
  expr?: string
  intensity?: number
  persona_id?: string
  account_id?: string
  project_id?: string
}

export interface AvatarMediaRecord {
  media_id: string
  request_id: string
  duration_ms: number
  preview_url: string
  frames_url: string
  audio_url: string
  source_asset_ids: string[]
}

export function resolveAvatarMediaBinding(
  models: VoiceModelBinding[],
  personaId?: string,
): AvatarMediaBinding | null {
  const usable = models.filter((model) => {
    if (model.state !== 'ready' && model.state !== 'published') return false
    const meta = model.train_meta || {}
    return Boolean(
      meta.voice_profile_id &&
        meta.voice_model_version_id &&
        meta.reference_asset_id,
    )
  })
  const preferred = usable.find(
    (model) =>
      model.state === 'published' &&
      (!personaId || model.persona_id === personaId),
  )
  const fallback = usable.find(
    (model) => !personaId || model.persona_id === personaId,
  )
  const selected = preferred || fallback
  const meta = selected?.train_meta
  if (!selected || !meta) return null
  return {
    voice_profile_id: String(meta.voice_profile_id),
    voice_model_version_id: String(meta.voice_model_version_id),
    reference_asset_id: String(meta.reference_asset_id),
    account_id: String(selected.account_id || ''),
    project_id: String(selected.project_id || ''),
    source_model_id: selected.model_id,
  }
}

export function avatarMediaUrl(base: string, path: string) {
  return `${base.replace(/\/$/, '')}${path.startsWith('/') ? path : `/${path}`}`
}
