import { useCallback, useEffect, useRef, useState } from 'react'

import { whoami } from '../../api'

export interface AdminSessionState {
  checking: boolean
  role: string
  accountId: string
  denied: boolean
  signedOut: boolean
  recheck: () => Promise<boolean>
}

export function useAdminSession(pollMs = 15_000): AdminSessionState {
  const [checking, setChecking] = useState(true)
  const [role, setRole] = useState('guest')
  const [accountId, setAccountId] = useState('')
  const [denied, setDenied] = useState(false)
  const [signedOut, setSignedOut] = useState(false)
  const mounted = useRef(true)

  const recheck = useCallback(async () => {
    try {
      const current = await whoami()
      if (!mounted.current) return false
      setRole(current.role)
      setAccountId(current.account_id)
      setSignedOut(!current.authenticated && !current.token_valid)
      setDenied(current.role !== 'admin')
      return current.role === 'admin'
    } catch {
      if (!mounted.current) return false
      setRole('guest')
      setAccountId('')
      setDenied(true)
      return false
    } finally {
      if (mounted.current) setChecking(false)
    }
  }, [])

  useEffect(() => {
    mounted.current = true
    void recheck()
    const timer = window.setInterval(() => { void recheck() }, pollMs)
    const onFocus = () => { void recheck() }
    const onVisibility = () => {
      if (!document.hidden) void recheck()
    }
    window.addEventListener('focus', onFocus)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      mounted.current = false
      window.clearInterval(timer)
      window.removeEventListener('focus', onFocus)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [pollMs, recheck])

  return { checking, role, accountId, denied, signedOut, recheck }
}
