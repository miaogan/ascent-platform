export type RuntimeProfile = 'public' | 'local'

/**
 * Public builds are safe by default. Restricted media can only be enabled by an
 * explicit local build profile; an unknown value also resolves to public.
 */
export function runtimeProfile(): RuntimeProfile {
  return import.meta.env.VITE_LDT_PROFILE === 'local' ? 'local' : 'public'
}

export function isLocalProfile(): boolean {
  return runtimeProfile() === 'local'
}
