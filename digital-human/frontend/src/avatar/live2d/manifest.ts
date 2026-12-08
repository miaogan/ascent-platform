export interface Live2DModelManifest {
  id: string
  title: string
  modelUrl: string
  sourceUrl: string
  license: string
  licenseUrl: string
  attribution: string
  publicRepositoryAllowed: boolean
  notes: string
}

/**
 * Hiyori is an official Live2D sample model. Its files stay outside the public
 * tree even though the sample license permits many uses, because the Cubism
 * Core binary is separately licensed and the repository does not redistribute
 * either local runtime directory.
 */
export const HIYORI_SAMPLE: Live2DModelManifest = {
  id: 'hiyori',
  title: 'Hiyori Momose (Live2D sample)',
  modelUrl: '/models/live2d/hiyori/Hiyori.model3.json',
  sourceUrl:
    'https://github.com/Live2D/CubismWebSamples/tree/develop/Samples/Resources/Hiyori',
  license: 'Live2D Free Material License + Sample Data Terms',
  licenseUrl: 'https://www.live2d.com/eula/live2d-sample-model-terms_en.html',
  attribution: 'This content uses sample data owned and copyrighted by Live2D Inc.',
  publicRepositoryAllowed: false,
  notes:
    'Technical evaluation only. Do not alter Hiyori Momose design. Review the enterprise release-license threshold before distribution.',
}

export function selectedLive2DModel(): Live2DModelManifest {
  const configuredUrl = String(import.meta.env.VITE_LIVE2D_MODEL_URL || '').trim()
  return configuredUrl
    ? {
        ...HIYORI_SAMPLE,
        id: String(import.meta.env.VITE_LIVE2D_MODEL_ID || 'configured').trim(),
        modelUrl: configuredUrl,
      }
    : HIYORI_SAMPLE
}

export function live2DConfiguredEnabled(): boolean {
  const configured = String(import.meta.env.VITE_LIVE2D_AVATAR || '').trim().toLowerCase()
  return configured === '1' || configured === 'true' || configured === 'on'
}
