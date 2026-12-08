import { describe, expect, it } from 'vitest'
import {
  avatarMediaUrl,
  resolveAvatarMediaBinding,
  type VoiceModelBinding,
} from './avatarMedia'

const ready: VoiceModelBinding = {
  model_id: 'voice-1',
  account_id: 'account-a',
  project_id: 'project-a',
  persona_id: 'persona-a',
  state: 'ready',
  train_meta: {
    voice_profile_id: 'profile-a',
    voice_model_version_id: 'version-a',
    reference_asset_id: 'ref-a',
  },
}

describe('avatar media product contract', () => {
  it('resolves a ready model only when all stable IDs are present', () => {
    expect(resolveAvatarMediaBinding([ready], 'persona-a')).toEqual({
      voice_profile_id: 'profile-a',
      voice_model_version_id: 'version-a',
      reference_asset_id: 'ref-a',
      account_id: 'account-a',
      project_id: 'project-a',
      source_model_id: 'voice-1',
    })
    expect(
      resolveAvatarMediaBinding(
        [{ ...ready, train_meta: { voice_profile_id: 'profile-a' } }],
        'persona-a',
      ),
    ).toBeNull()
  })

  it('prefers a published model for the selected persona', () => {
    const published = {
      ...ready,
      model_id: 'voice-2',
      state: 'published',
      train_meta: {
        voice_profile_id: 'profile-b',
        voice_model_version_id: 'version-b',
        reference_asset_id: 'ref-b',
      },
    }
    expect(resolveAvatarMediaBinding([ready, published], 'persona-a')).toMatchObject({
      source_model_id: 'voice-2',
      voice_profile_id: 'profile-b',
    })
  })

  it('joins API base paths without leaking a doubled slash', () => {
    expect(avatarMediaUrl('/api/', '/avatar/media')).toBe('/api/avatar/media')
    expect(avatarMediaUrl('http://localhost:8766', 'avatar/media')).toBe(
      'http://localhost:8766/avatar/media',
    )
  })
})
