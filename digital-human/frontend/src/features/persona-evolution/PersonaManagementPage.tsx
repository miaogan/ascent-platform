import { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'

import { ApiError, listPersonas, listTeams, type TeamListResponse } from '../../api'
import AccessDenied from './AccessDenied'
import ActionDialog from './ActionDialog'
import DecisionBar from './DecisionBar'
import EvidencePanel from './EvidencePanel'
import ReviewWorkbench from './ReviewWorkbench'
import VersionDetail from './VersionDetail'
import VersionTimeline from './VersionTimeline'
import {
  AmbiguousWriteError,
  getDraft,
  getEvidence,
  getVersion,
  isAlreadyPublishedConflict,
  isDraftBaseConflict,
  listDrafts,
  listVersions,
  publishDraft,
  rollbackVersion,
} from './api'
import { ledgerFingerprint, sameLedgerFingerprint } from './diff'
import type {
  EvolutionEvidence,
  LedgerFingerprint,
  ModuleState,
  PersonaDraft,
  PersonaProfile,
  PersonaVersion,
  ScopeSelection,
  UnknownOperation,
} from './types'
import { useAdminSession } from './useAdminSession'
import './persona-management.css'

interface PersonaOption {
  id: string
  name: string
}

interface DetailState {
  kind: 'version' | 'draft' | null
  id: string
  version: PersonaVersion | null
  draft: PersonaDraft | null
  base: PersonaVersion | null
  status: ModuleState<unknown>['status']
  error: string | null
  stale: boolean
  requestKey: string
}

interface ListBundle {
  ok: boolean
  versions: PersonaVersion[]
  drafts: PersonaDraft[]
}

interface ActionState {
  action: 'publish' | 'rollback'
  targetId: string
  fingerprint: LedgerFingerprint
  beforeVersionIds: string[]
}

const EMPTY_DETAIL: DetailState = {
  kind: null,
  id: '',
  version: null,
  draft: null,
  base: null,
  status: 'idle',
  error: null,
  stale: false,
  requestKey: '',
}

function emptyModule<T>(data: T): ModuleState<T> {
  return { data, status: 'idle', error: null, stale: false, requestKey: '' }
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function isAccessError(error: unknown): error is ApiError {
  return error instanceof ApiError && (error.status === 401 || error.status === 403)
}

function personaOptions(response: Awaited<ReturnType<typeof listPersonas>>): PersonaOption[] {
  return (response.personas || []).map((persona) =>
    typeof persona === 'string'
      ? { id: persona, name: persona }
      : { id: persona.persona_id, name: persona.name || persona.persona_id }
  )
}

function teamIds(response: TeamListResponse | null): string[] {
  return Object.keys(response?.teams || {}).sort()
}

function teamForPersona(response: TeamListResponse | null, personaId: string): string {
  for (const [teamId, members] of Object.entries(response?.teams || {})) {
    if (Array.isArray(members) && members.includes(personaId)) return teamId
  }
  return '_default'
}

function pendingKey(scopeKey: string, action: string, targetId: string): string {
  return `persona-management:pending:${scopeKey}:${action}:${targetId}`
}

function resumeKey(): string {
  return 'persona-management:resume'
}

export function PersonaManagementRoute() {
  const session = useAdminSession()
  if (session.checking) {
    return (
      <div className="persona-route-check" role="status">
        <span className="spin-sm" />
        正在校验人格管理权限…
      </div>
    )
  }
  if (session.denied) {
    return <AccessDenied signedOut={session.signedOut} onRetry={() => window.location.reload()} />
  }
  return <PersonaManagementPage />
}

export default function PersonaManagementPage() {
  const session = useAdminSession()
  const [searchParams, setSearchParams] = useSearchParams()
  const [accessDenied, setAccessDenied] = useState(false)
  const [signedOut, setSignedOut] = useState(false)
  const [personas, setPersonas] = useState<PersonaOption[]>([])
  const [activePersonaId, setActivePersonaId] = useState('')
  const [teams, setTeams] = useState<TeamListResponse | null>(null)
  const [scopeStatus, setScopeStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const [scopeError, setScopeError] = useState('')
  const [versions, setVersions] = useState<ModuleState<PersonaVersion[]>>(
    emptyModule([]),
  )
  const [drafts, setDrafts] = useState<ModuleState<PersonaDraft[]>>(
    emptyModule([]),
  )
  const [detail, setDetail] = useState<DetailState>(EMPTY_DETAIL)
  const [evidence, setEvidence] = useState<ModuleState<EvolutionEvidence | null>>(
    emptyModule(null),
  )
  const [listsDone, setListsDone] = useState(false)
  const [detailReload, setDetailReload] = useState(0)
  const [refreshLabel, setRefreshLabel] = useState('')
  const [deepLinkNotice, setDeepLinkNotice] = useState('')
  const [conflict, setConflict] = useState('')
  const [preservedNote, setPreservedNote] = useState('')
  const [dialog, setDialog] = useState<ActionState | null>(null)
  const [note, setNote] = useState('')
  const [dialogError, setDialogError] = useState('')
  const [ledgerChanged, setLedgerChanged] = useState(false)
  const [busy, setBusy] = useState(false)
  const [reconciling, setReconciling] = useState(false)
  const [unknown, setUnknown] = useState<UnknownOperation | null>(null)
  const [verification, setVerification] = useState('')

  const scopeKeyRef = useRef('')
  const scopeRef = useRef<ScopeSelection | null>(null)
  const listController = useRef<AbortController | null>(null)
  const detailController = useRef<AbortController | null>(null)
  const evidenceController = useRef<AbortController | null>(null)
  const writeController = useRef<AbortController | null>(null)
  const writeInFlight = useRef(false)
  const listGeneration = useRef(0)
  const detailGeneration = useRef(0)

  const urlPersona = searchParams.get('persona') || ''
  const urlTeam = searchParams.get('team') || ''
  const profile: PersonaProfile = searchParams.get('profile') === 'public' ? 'public' : 'private'
  const shareable = searchParams.get('shareable') === 'true'
  const versionParam = searchParams.get('version') || ''
  const draftParam = searchParams.get('draft') || ''
  const scope = useMemo<ScopeSelection | null>(
    () => urlPersona ? {
      persona_id: urlPersona,
      team_id: urlTeam || '_default',
      profile,
      shareable: profile === 'public' ? true : shareable,
    } : null,
    [profile, shareable, urlPersona, urlTeam],
  )
  const scopeKey = scope
    ? `${scope.persona_id}|${scope.team_id}|${scope.profile}|${scope.shareable}`
    : ''
  scopeKeyRef.current = scopeKey
  scopeRef.current = scope

  const setScopeUrl = (
    nextPersona: string,
    nextTeam: string,
    nextProfile: PersonaProfile,
    nextShareable: boolean,
    selection?: { kind: 'version' | 'draft'; id: string } | null,
  ) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current)
      next.set('persona', nextPersona)
      next.set('team', nextTeam)
      next.set('profile', nextProfile)
      next.set('shareable', String(nextProfile === 'public' ? true : nextShareable))
      next.delete('version')
      next.delete('draft')
      if (selection?.kind === 'version') next.set('version', selection.id)
      if (selection?.kind === 'draft') next.set('draft', selection.id)
      return next
    }, { replace: true })
  }

  const clearBusinessData = () => {
    listController.current?.abort()
    detailController.current?.abort()
    evidenceController.current?.abort()
    writeController.current?.abort()
    setVersions(emptyModule([]))
    setDrafts(emptyModule([]))
    setDetail(EMPTY_DETAIL)
    setEvidence(emptyModule(null))
    setUnknown(null)
    setVerification('')
    setConflict('')
    setDeepLinkNotice('')
  }

  const captureAccessFailure = (error: ApiError, pending: string) => {
    listController.current?.abort()
    detailController.current?.abort()
    evidenceController.current?.abort()
    clearBusinessData()
    setAccessDenied(true)
    setSignedOut(error.status === 401)
    if (error.status === 401) {
      try {
        sessionStorage.setItem(resumeKey(), JSON.stringify({
          returnTo: window.location.pathname + window.location.search,
          scopeKey,
          note: pending,
          action: dialog?.action || '',
          targetId: dialog?.targetId || '',
        }))
        if (pending) setPreservedNote(pending)
      } catch { /* private mode */ }
    }
  }

  useEffect(() => {
    if (!session.checking && session.denied) {
      clearBusinessData()
      setAccessDenied(true)
      setSignedOut(session.signedOut)
      setScopeStatus('ready')
    }
  }, [session.checking, session.denied, session.signedOut])

  useEffect(() => {
    if (session.checking || session.denied || accessDenied) return
    const controller = new AbortController()
    setScopeStatus('loading')
    setScopeError('')
    void (async () => {
      const [personaResult, teamResult] = await Promise.allSettled([
        listPersonas(),
        listTeams(),
      ])
      if (controller.signal.aborted) return
      if (personaResult.status === 'rejected') {
        if (isAccessError(personaResult.reason)) {
          captureAccessFailure(personaResult.reason, '')
        } else {
          setScopeStatus('error')
          setScopeError(errorText(personaResult.reason))
        }
        return
      }
      const options = personaOptions(personaResult.value)
      setPersonas(options)
      setActivePersonaId(
        options.some((item) => item.id === personaResult.value.active)
          ? personaResult.value.active
          : options[0]?.id || '',
      )
      setTeams(teamResult.status === 'fulfilled' ? teamResult.value : null)
      setScopeStatus('ready')
    })()
    return () => controller.abort()
  }, [accessDenied, session.checking, session.denied])

  useEffect(() => {
    if (scopeStatus !== 'ready' || !personas.length) return
    const currentPersona = personas.some((item) => item.id === urlPersona)
      ? urlPersona
      : personas.some((item) => item.id === activePersonaId)
        ? activePersonaId
        : personas[0]?.id || ''
    if (!currentPersona) return
    const currentTeam = urlTeam || teamForPersona(teams, currentPersona)
    const nextShareable = profile === 'public' ? true : shareable
    if (
      currentPersona !== urlPersona
      || currentTeam !== urlTeam
      || nextShareable !== shareable
      || searchParams.get('profile') !== profile
    ) {
      setScopeUrl(
        currentPersona,
        currentTeam,
        profile,
        nextShareable,
        null,
      )
    }
  }, [activePersonaId, personas, profile, scopeStatus, searchParams, shareable, teams, urlPersona, urlTeam])

  const chooseFallback = (
    availableVersions: PersonaVersion[],
    availableDrafts: PersonaDraft[],
    message: string,
  ) => {
    setDeepLinkNotice(message)
    setSearchParams((current) => {
      const next = new URLSearchParams(current)
      next.delete('version')
      next.delete('draft')
      const pendingDraft = availableDrafts.find((item) => item.status === 'draft')
      if (availableVersions[0]) next.set('version', availableVersions[0].version_id)
      else if (pendingDraft) next.set('draft', pendingDraft.draft_id)
      return next
    }, { replace: true })
  }

  async function loadListBundle(
    currentScope: ScopeSelection,
    key: string,
    controller: AbortController,
    refresh: boolean,
    pendingNote = '',
  ): Promise<ListBundle> {
    const generation = ++listGeneration.current
    const requestKey = `${key}|lists|${generation}`
    setListsDone(false)
    setVersions((current) => ({
      data: refresh ? current.data : [],
      status: refresh ? 'refreshing' : 'loading',
      error: null,
      stale: refresh ? current.stale : false,
      requestKey,
    }))
    setDrafts((current) => ({
      data: refresh ? current.data : [],
      status: refresh ? 'refreshing' : 'loading',
      error: null,
      stale: refresh ? current.stale : false,
      requestKey,
    }))
    const [versionResult, draftResult] = await Promise.allSettled([
      listVersions(currentScope, controller.signal),
      listDrafts(currentScope, controller.signal),
    ])
    if (
      controller.signal.aborted
      || scopeKeyRef.current !== key
      || generation !== listGeneration.current
    ) {
      return { ok: false, versions: [], drafts: [] }
    }
    const accessError = [
      versionResult.status === 'rejected' ? versionResult.reason : null,
      draftResult.status === 'rejected' ? draftResult.reason : null,
    ].find(isAccessError)
    if (accessError) {
      captureAccessFailure(accessError, pendingNote)
      setListsDone(true)
      return { ok: false, versions: [], drafts: [] }
    }
    let nextVersions = versions.data
    let nextDrafts = drafts.data
    if (versionResult.status === 'fulfilled') {
      nextVersions = versionResult.value.versions || []
      setVersions({
        data: nextVersions,
        status: 'ready',
        error: null,
        stale: false,
        requestKey,
      })
    } else {
      setVersions((current) => ({
        data: current.data,
        status: current.data.length ? 'ready' : 'error',
        error: errorText(versionResult.reason),
        stale: refresh && current.data.length > 0,
        requestKey,
      }))
    }
    if (draftResult.status === 'fulfilled') {
      nextDrafts = draftResult.value.drafts || []
      setDrafts({
        data: nextDrafts,
        status: 'ready',
        error: null,
        stale: false,
        requestKey,
      })
    } else {
      setDrafts((current) => ({
        data: current.data,
        status: current.data.length ? 'ready' : 'error',
        error: errorText(draftResult.reason),
        stale: refresh && current.data.length > 0,
        requestKey,
      }))
    }
    setListsDone(true)
    return {
      ok: versionResult.status === 'fulfilled'
        && draftResult.status === 'fulfilled',
      versions: nextVersions,
      drafts: nextDrafts,
    }
  }

  useEffect(() => {
    clearBusinessData()
    setListsDone(false)
    if (
      !scope
      || scopeStatus !== 'ready'
      || session.checking
      || session.denied
      || accessDenied
    ) return
    const controller = new AbortController()
    listController.current = controller
    void loadListBundle(scope, scopeKey, controller, false)
    const resume = (() => {
      try { return JSON.parse(sessionStorage.getItem(resumeKey()) || 'null') }
      catch { return null }
    })()
    if (resume?.scopeKey === scopeKey && resume?.note) setPreservedNote(String(resume.note))
    return () => controller.abort()
  }, [accessDenied, scopeKey, scopeStatus, session.checking, session.denied])

  useEffect(() => {
    if (!scope || !listsDone || accessDenied) return
    const requestedKind = versionParam ? 'version' : draftParam ? 'draft' : null
    const requestedId = versionParam || draftParam
    if (!requestedKind) {
      const latest = versions.data[0]
      const pendingDraft = drafts.data.find((item) => item.status === 'draft')
      if (latest) {
        setSearchParams((current) => {
          const next = new URLSearchParams(current)
          next.set('version', latest.version_id)
          next.delete('draft')
          return next
        }, { replace: true })
      } else if (pendingDraft) {
        setSearchParams((current) => {
          const next = new URLSearchParams(current)
          next.delete('version')
          next.set('draft', pendingDraft.draft_id)
          return next
        }, { replace: true })
      }
      return
    }

    const controller = new AbortController()
    detailController.current?.abort()
    detailController.current = controller
    evidenceController.current?.abort()
    const generation = ++detailGeneration.current
    const requestKey = `${scopeKey}|${requestedKind}|${requestedId}|${generation}`
    const preserving = detail.kind === requestedKind && detail.id === requestedId
    setDetail((current) => preserving ? {
      ...current,
      status: 'refreshing',
      error: null,
      requestKey,
    } : {
      kind: requestedKind,
      id: requestedId,
      version: null,
      draft: null,
      base: null,
      status: 'loading',
      error: null,
      stale: false,
      requestKey,
    })
    setConflict('')
    setEvidence(emptyModule(null))
    void (async () => {
      try {
        if (requestedKind === 'version') {
          const selected = await getVersion(scope, requestedId, controller.signal)
          let base: PersonaVersion | null = null
          if (selected.base_version_id) {
            base = versions.data.find((item) => item.version_id === selected.base_version_id) || null
            if (!base) {
              try {
                base = await getVersion(scope, selected.base_version_id, controller.signal)
              } catch (baseError) {
                if (isAccessError(baseError)) throw baseError
                if (!(baseError instanceof ApiError && baseError.status === 404)) throw baseError
              }
            }
          }
          if (
            controller.signal.aborted
            || detailGeneration.current !== generation
            || scopeKeyRef.current !== scopeKey
          ) return
          setDetail({
            kind: 'version',
            id: requestedId,
            version: selected,
            draft: null,
            base,
            status: 'ready',
            error: selected.base_version_id && !base
              ? `基线版本 ${selected.base_version_id} 的详情不可用，Diff 已停止生成。`
              : null,
            stale: false,
            requestKey,
          })
        } else {
          const selected = await getDraft(scope, requestedId, controller.signal)
          if (
            controller.signal.aborted
            || detailGeneration.current !== generation
            || scopeKeyRef.current !== scopeKey
          ) return
          setDetail({
            kind: 'draft',
            id: requestedId,
            version: null,
            draft: selected,
            base: null,
            status: 'ready',
            error: null,
            stale: false,
            requestKey,
          })
          if (selected.evidence_id) {
            const evidenceAbort = new AbortController()
            evidenceController.current?.abort()
            evidenceController.current = evidenceAbort
            setEvidence((current) => {
              const preservingEvidence = current.data?.evidence_id === selected.evidence_id
              return {
                data: preservingEvidence ? current.data : null,
                status: preservingEvidence ? 'refreshing' : 'loading',
                error: null,
                stale: preservingEvidence ? current.stale : false,
                requestKey: `${requestKey}|evidence`,
              }
            })
            try {
              const loaded = await getEvidence(scope, selected.evidence_id, evidenceAbort.signal)
              if (!evidenceAbort.signal.aborted && scopeKeyRef.current === scopeKey) {
                setEvidence({
                  data: loaded,
                  status: 'ready',
                  error: null,
                  stale: false,
                  requestKey: `${requestKey}|evidence`,
                })
              }
            } catch (evidenceError) {
              if (isAccessError(evidenceError)) captureAccessFailure(evidenceError, preservedNote)
              else if (!evidenceAbort.signal.aborted) {
                setEvidence((current) => ({
                  data: current.data,
                  status: current.data ? 'ready' : 'error',
                  error: errorText(evidenceError),
                  stale: Boolean(current.data),
                  requestKey: `${requestKey}|evidence`,
                }))
              }
            }
          } else {
            setEvidence({
              data: null,
              status: 'ready',
              error: null,
              stale: false,
              requestKey: `${requestKey}|evidence`,
            })
          }
        }
      } catch (error) {
        if (isAccessError(error)) {
          captureAccessFailure(error, preservedNote)
          return
        }
        if (controller.signal.aborted) return
        if (error instanceof ApiError && error.status === 404) {
          chooseFallback(
            versions.data,
            drafts.data,
            `${requestedKind === 'version' ? '版本' : '草稿'}深链接已不存在，已保留台账并回到可用选择。`,
          )
          return
        }
        setDetail((current) => {
          const hasData = Boolean(current.version || current.draft)
          return {
            ...current,
            status: hasData ? 'ready' : 'error',
            error: errorText(error),
            stale: hasData,
          }
        })
      }
    })()
    return () => controller.abort()
  }, [
    accessDenied,
    detailReload,
    draftParam,
    drafts.data,
    listsDone,
    scopeKey,
    versionParam,
    versions.data,
  ])

  const staleWrites = Boolean(versions.error)
    || Boolean(drafts.error)
    || Boolean(evidence.error)
    || versions.stale
    || drafts.stale
    || detail.stale
    || Boolean(versions.error && versions.data.length)
    || Boolean(drafts.error && drafts.data.length)
  const selectedVersion = detail.kind === 'version' ? detail.version : null
  const selectedDraft = detail.kind === 'draft' ? detail.draft : null
  const latestVersion = versions.data[0] || null
  const scopeRecord = selectedVersion?.scope
    || selectedDraft?.scope
    || versions.data[0]?.scope
    || drafts.data[0]?.scope

  const selectVersion = (id: string) => {
    setConflict('')
    setEvidence(emptyModule(null))
    setDetail({ ...EMPTY_DETAIL, kind: 'version', id, status: 'loading' })
    setSearchParams((current) => {
      const next = new URLSearchParams(current)
      next.set('version', id)
      next.delete('draft')
      return next
    }, { replace: true })
  }

  const selectDraft = (id: string) => {
    setConflict('')
    setEvidence(emptyModule(null))
    setDetail({ ...EMPTY_DETAIL, kind: 'draft', id, status: 'loading' })
    setSearchParams((current) => {
      const next = new URLSearchParams(current)
      next.delete('version')
      next.set('draft', id)
      return next
    }, { replace: true })
  }

  const refreshAll = async () => {
    if (!scope || busy || reconciling) return
    const controller = new AbortController()
    listController.current?.abort()
    listController.current = controller
    setRefreshLabel('正在刷新台账…')
    const result = await loadListBundle(scope, scopeKey, controller, true)
    setRefreshLabel(result.ok ? '刷新完成' : '刷新未完成，已保留最后一次成功数据')
    setDetailReload((value) => value + 1)
    window.setTimeout(() => setRefreshLabel(''), 3500)
  }

  const openPublish = () => {
    if (!selectedDraft || !scope) return
    const saved = (() => {
      try { return sessionStorage.getItem(pendingKey(scopeKey, 'publish', selectedDraft.draft_id)) || '' }
      catch { return '' }
    })()
    setDialog({
      action: 'publish',
      targetId: selectedDraft.draft_id,
      fingerprint: ledgerFingerprint(versions.data),
      beforeVersionIds: versions.data.map((item) => item.version_id),
    })
    setNote(saved || preservedNote)
    setDialogError('')
    setLedgerChanged(false)
  }

  const openRollback = () => {
    if (!selectedVersion || !scope) return
    const saved = (() => {
      try { return sessionStorage.getItem(pendingKey(scopeKey, 'rollback', selectedVersion.version_id)) || '' }
      catch { return '' }
    })()
    setDialog({
      action: 'rollback',
      targetId: selectedVersion.version_id,
      fingerprint: ledgerFingerprint(versions.data),
      beforeVersionIds: versions.data.map((item) => item.version_id),
    })
    setNote(saved || preservedNote)
    setDialogError('')
    setLedgerChanged(false)
  }

  const persistNote = (action: string, targetId: string, value: string) => {
    try {
      if (value) sessionStorage.setItem(pendingKey(scopeKey, action, targetId), value)
      else sessionStorage.removeItem(pendingKey(scopeKey, action, targetId))
    } catch { /* private mode */ }
  }

  const finishSuccess = (
    action: 'publish' | 'rollback',
    targetId: string,
    versionId: string,
    message: string,
  ) => {
    persistNote(action, targetId, '')
    setPreservedNote('')
    setUnknown(null)
    setVerification(message)
    setDialog(null)
    setNote('')
    selectVersion(versionId)
  }

  const handlePublish = async () => {
    if (!dialog || !scope || !selectedDraft || busy || writeInFlight.current) return
    if (!note.trim()) return
    writeInFlight.current = true
    persistNote('publish', dialog.targetId, note)
    setBusy(true)
    setDialogError('')
    const controller = new AbortController()
    writeController.current = controller
    try {
      const admin = await session.recheck()
      if (!admin) throw new ApiError(403, '管理员权限已撤销')
      const published = await publishDraft(scope, dialog.targetId, note.trim(), controller.signal)
      const result = await loadListBundle(scope, scopeKey, controller, true, note)
      const newVersion = result.versions.find(
        (version) => version.version_id === published.version.version_id,
      )
      const readDraft = result.drafts.find((draft) => draft.draft_id === dialog.targetId)
      const firstPublishHasPair = dialog.beforeVersionIds.length > 0
        || result.versions.some((version) => version.status === 'baseline')
      if (
        !result.ok
        || !newVersion
        || readDraft?.status !== 'published'
        || readDraft.published_version_id !== published.version.version_id
        || !firstPublishHasPair
      ) {
        throw new AmbiguousWriteError('台账未能确认本次发布', null, 'network')
      }
      finishSuccess(
        'publish',
        dialog.targetId,
        newVersion.version_id,
        `发布已核对 · ${newVersion.version_id} 已在台账中出现，且草稿标记为 published。`,
      )
    } catch (rawError) {
      if (isAccessError(rawError)) {
        captureAccessFailure(rawError, note)
        return
      }
      if (rawError instanceof AmbiguousWriteError) {
        setUnknown({
          action: 'publish',
          targetId: dialog.targetId,
          note,
          startedAt: Date.now(),
          beforeVersionIds: dialog.beforeVersionIds,
          message: rawError.message,
        })
        setDialog(null)
        setPreservedNote(note)
        return
      }
      if (isDraftBaseConflict(rawError)) {
        setConflict('active persona changed after draft creation · stale。Diff 与发布说明仍保留，发布已禁用。')
        setPreservedNote(note)
        setDialog(null)
        return
      }
      if (isAlreadyPublishedConflict(rawError)) {
        const result = await loadListBundle(scope, scopeKey, controller, true, note)
        const readDraft = result.drafts.find((draft) => draft.draft_id === dialog.targetId)
        if (readDraft?.status === 'published' && readDraft.published_version_id) {
          finishSuccess(
            'publish',
            dialog.targetId,
            readDraft.published_version_id,
            '草稿已经发布；已切换到原发布版本，没有创建重复版本。',
          )
        } else {
          setDialogError('草稿已不是可发布状态，但台账尚未给出可核对的 published_version_id。')
        }
        return
      }
      setDialogError(errorText(rawError))
    } finally {
      writeInFlight.current = false
      setBusy(false)
    }
  }

  const handleRollback = async () => {
    if (!dialog || !scope || busy || writeInFlight.current) return
    if (!note.trim()) return
    writeInFlight.current = true
    persistNote('rollback', dialog.targetId, note)
    setBusy(true)
    setDialogError('')
    const controller = new AbortController()
    writeController.current = controller
    try {
      const admin = await session.recheck()
      if (!admin) throw new ApiError(403, '管理员权限已撤销')
      const currentRows = await listVersions(scope, controller.signal)
      if (!sameLedgerFingerprint(dialog.fingerprint, currentRows.versions || [])) {
        const nextFingerprint = ledgerFingerprint(currentRows.versions || [])
        setVersions({
          data: currentRows.versions || [],
          status: 'ready',
          error: null,
          stale: false,
          requestKey: `${scopeKey}|ledger-check`,
        })
        setDialog((current) => current ? { ...current, fingerprint: nextFingerprint } : current)
        setLedgerChanged(true)
        return
      }
      const rolledBack = await rollbackVersion(
        scope,
        dialog.targetId,
        note.trim(),
        controller.signal,
      )
      const result = await loadListBundle(scope, scopeKey, controller, true, note)
      const newVersion = result.versions.find(
        (version) => version.version_id === rolledBack.version.version_id,
      )
      const restoredMatches =
        rolledBack.restored_version_id === dialog.targetId
        && newVersion?.restored_version_id === dialog.targetId
      if (!result.ok || !newVersion || newVersion.status !== 'rollback' || !restoredMatches) {
        throw new AmbiguousWriteError('台账未能确认本次回滚', null, 'network')
      }
      finishSuccess(
        'rollback',
        dialog.targetId,
        newVersion.version_id,
        `回滚已核对 · ${newVersion.version_id} 的 restored_version_id 与目标版本一致。`,
      )
    } catch (rawError) {
      if (isAccessError(rawError)) {
        captureAccessFailure(rawError, note)
        return
      }
      if (rawError instanceof AmbiguousWriteError) {
        setUnknown({
          action: 'rollback',
          targetId: dialog.targetId,
          note,
          startedAt: Date.now(),
          beforeVersionIds: dialog.beforeVersionIds,
          message: rawError.message,
        })
        setDialog(null)
        setPreservedNote(note)
        return
      }
      setDialogError(errorText(rawError))
    } finally {
      writeInFlight.current = false
      setBusy(false)
    }
  }

  const recheckUnknown = async () => {
    if (!scope || !unknown || reconciling) return
    setReconciling(true)
    const controller = new AbortController()
    try {
      const result = await loadListBundle(scope, scopeKey, controller, true, unknown.note)
      if (unknown.action === 'publish') {
        const draft = result.drafts.find((item) => item.draft_id === unknown.targetId)
        const version = draft?.published_version_id
          ? result.versions.find((item) => item.version_id === draft.published_version_id)
          : null
        if (draft?.status === 'published' && version) {
          finishSuccess(
            'publish',
            unknown.targetId,
            version.version_id,
            '重新核对确认发布成功；已选中 published_version_id 对应的版本。',
          )
        } else {
          setUnknown((current) => current ? {
            ...current,
            message: '重新核对完成，但台账中仍没有匹配的发布结果。',
          } : current)
        }
      } else {
        const before = new Set(unknown.beforeVersionIds)
        const rollback = result.versions.find((item) =>
          !before.has(item.version_id)
          && item.status === 'rollback'
          && item.restored_version_id === unknown.targetId
        )
        if (rollback) {
          finishSuccess(
            'rollback',
            unknown.targetId,
            rollback.version_id,
            '重新核对确认回滚成功；新增 rollback 版本与目标版本匹配。',
          )
        } else {
          setUnknown((current) => current ? {
            ...current,
            message: '重新核对完成，但仍未找到本次新增的匹配 rollback 版本。',
          } : current)
        }
      }
    } catch (error) {
      if (isAccessError(error)) captureAccessFailure(error, unknown.note)
      else setUnknown((current) => current ? { ...current, message: `重新核对失败：${errorText(error)}` } : current)
    } finally {
      setReconciling(false)
    }
  }

  const changeScope = (
    next: Partial<ScopeSelection>,
  ) => {
    if (!scope || busy) return
    clearBusinessData()
    const nextProfile = next.profile ?? scope.profile
    const nextPersona = next.persona_id ?? scope.persona_id
    const nextTeam = next.team_id
      ?? (next.persona_id ? teamForPersona(teams, nextPersona) : scope.team_id)
    setScopeUrl(
      nextPersona,
      nextTeam,
      nextProfile,
      nextProfile === 'public' ? true : (next.shareable ?? scope.shareable),
      null,
    )
  }

  if (session.checking) {
    return (
      <div className="persona-route-check" role="status">
        <span className="spin-sm" />
        正在校验权限并准备人格管理控制台…
      </div>
    )
  }
  if (accessDenied || session.denied) {
    return (
      <AccessDenied
        signedOut={signedOut || session.signedOut}
        onRetry={() => window.location.reload()}
      />
    )
  }
  if (scopeStatus === 'error') {
    return (
      <div className="persona-route-check error" role="alert">
        <strong>人格列表读取失败</strong>
        <span>{scopeError}</span>
        <button type="button" className="btn" onClick={() => window.location.reload()}>
          重试加载
        </button>
      </div>
    )
  }

  if (scopeStatus === 'loading') {
    return <PageSkeleton />
  }

  if (!personas.length) {
    return (
      <div className="persona-page">
        <div className="persona-neutral tall page">
          <strong>没有可管理的人格</strong>
          <span>当前管理员账号尚未获得任何人格作用域。</span>
        </div>
      </div>
    )
  }

  if (!scope) {
    return <PageSkeleton />
  }

  const latestLabel = latestVersion
    ? `v${latestVersion.version_no} · ${latestVersion.version_id}`
    : '尚无台账版本'
  return (
    <main className="persona-page">
      <header className="persona-page-header">
        <div>
          <span className="persona-eyebrow">PERSONA GOVERNANCE</span>
          <h1>人格管理</h1>
          <p>审阅证据、核对版本，并在人工确认后发布或追加回滚版本。</p>
        </div>
        <div className="persona-header-actions">
          <span className="persona-status status-online">admin · 已授权</span>
          <button
            type="button"
            className="btn"
            disabled={busy || reconciling || versions.status === 'refreshing'}
            onClick={() => { void refreshAll() }}
          >
            {refreshLabel || (versions.status === 'refreshing' ? '刷新中…' : '刷新台账')}
          </button>
        </div>
      </header>

      <section className="persona-scope" aria-label="人格作用域">
        <label>
          <span>人格</span>
          <select
            className="select"
            value={scope.persona_id}
            disabled={busy}
            onChange={(event) => changeScope({ persona_id: event.target.value })}
          >
            {personas.map((persona) => (
              <option key={persona.id} value={persona.id}>{persona.name}</option>
            ))}
          </select>
        </label>
        <label>
          <span>团队</span>
          <select
            className="select"
            value={scope.team_id}
            disabled={busy}
            onChange={(event) => changeScope({ team_id: event.target.value })}
          >
            {(teamIds(teams).includes(scope.team_id)
              ? teamIds(teams)
              : [scope.team_id, ...teamIds(teams)]
            ).map((team) => <option key={team} value={team}>{team}</option>)}
          </select>
        </label>
        <label>
          <span>档案</span>
          <select
            className="select"
            value={scope.profile}
            disabled={busy}
            onChange={(event) => changeScope({ profile: event.target.value as PersonaProfile })}
          >
            <option value="private">private</option>
            <option value="public">public</option>
          </select>
        </label>
        <label className="persona-check">
          <input
            type="checkbox"
            checked={scope.shareable}
            disabled={busy || scope.profile === 'public'}
            onChange={(event) => changeScope({ shareable: event.target.checked })}
          />
          <span>shareable</span>
        </label>
        <div className="persona-scope-ledger">
          <span>台账最新版本</span>
          <b>{latestLabel}</b>
        </div>
      </section>

      <section className="persona-scope-codes" aria-label="作用域标识">
        <code>tenant_id: {scopeRecord?.tenant_id || '读取中'}</code>
        <code>account_id: {scopeRecord?.account_id || session.accountId || '读取中'}</code>
        <code>persona_id: {scope.persona_id}</code>
        <code>team_id: {scope.team_id}</code>
        <code>profile: {scope.profile}</code>
        <code>shareable: {String(scope.shareable)}</code>
      </section>

      {refreshLabel && <div className="persona-refresh-strip" role="status">{refreshLabel}</div>}
      {deepLinkNotice && (
        <div className="persona-notice" role="status">
          <span>{deepLinkNotice}</span>
          <button type="button" aria-label="关闭提示" onClick={() => setDeepLinkNotice('')}>×</button>
        </div>
      )}
      {preservedNote && (
        <div className="persona-preserved-note">
          <strong>未提交说明已保留</strong>
          <p>{preservedNote}</p>
        </div>
      )}
      <div className="persona-layout">
        <VersionTimeline
          versions={versions.data}
          drafts={drafts.data}
          selectedKind={detail.kind}
          selectedId={detail.id}
          loading={versions.status === 'loading'}
          error={versions.error}
          stale={versions.stale}
          onSelectVersion={selectVersion}
          onSelectDraft={selectDraft}
          onRetry={() => { void refreshAll() }}
        />
        {detail.kind === 'draft' ? (
          <ReviewWorkbench
            draft={selectedDraft}
            loading={detail.status === 'loading' || detail.status === 'refreshing'}
            error={detail.error}
            stale={conflict ? true : detail.stale}
            conflict={conflict}
            onRetry={() => { void refreshAll() }}
          />
        ) : (
          <VersionDetail
            version={selectedVersion}
            base={detail.base}
            loading={detail.status === 'loading' || detail.status === 'refreshing'}
            error={detail.error}
            stale={detail.stale}
            onRetry={() => { void refreshAll() }}
          />
        )}
        <EvidencePanel
          evidence={evidence.data}
          inlineItems={selectedVersion?.source_evidence || selectedDraft?.source_evidence || []}
          memories={selectedVersion?.core_memories || selectedDraft?.core_memories || []}
          narrative={selectedVersion?.self_narrative || selectedDraft?.self_narrative || ''}
          boundaries={selectedDraft?.privacy_boundaries}
          loading={evidence.status === 'loading' || evidence.status === 'refreshing'}
          error={evidence.error}
          onRetry={() => { void refreshAll() }}
        />
      </div>
      <DecisionBar
        draft={selectedDraft}
        version={selectedVersion}
        latestVersionId={latestVersion?.version_id || ''}
        stale={staleWrites}
        conflict={Boolean(conflict)}
        locked={busy || reconciling}
        unknown={unknown}
        verification={verification}
        onPublish={openPublish}
        onRollback={openRollback}
        onRecheck={() => { void recheckUnknown() }}
      />
      {dialog && (
        <ActionDialog
          title={dialog.action === 'publish' ? '确认发布此草稿' : '确认回滚到此版本'}
          description={dialog.action === 'publish'
            ? '发布将追加台账版本并写入当前人格。不会乐观更新，也不提供自动重发。'
            : '回滚只会追加新的 rollback 版本，不会覆盖历史。发送前会再次核对台账摘要。'}
          note={note}
          onNote={(value) => {
            setNote(value)
            persistNote(dialog.action, dialog.targetId, value)
          }}
          busy={busy}
          error={dialogError}
          ledgerChanged={ledgerChanged}
          confirmLabel={ledgerChanged ? '已核对变化，重新确认' : '确认并提交'}
          onConfirm={() => {
            if (dialog.action === 'publish') void handlePublish()
            else void handleRollback()
          }}
          onClose={() => {
            if (busy) return
            setDialog(null)
            setDialogError('')
            setLedgerChanged(false)
          }}
        />
      )}
      <div className="sr-only" aria-live="polite">
        {versions.status === 'ready' && drafts.status === 'ready'
          ? `人格版本加载完成，共 ${versions.data.length} 个版本，${drafts.data.length} 个草稿。`
          : ''}
        {verification}
      </div>
    </main>
  )
}

function PageSkeleton() {
  return (
    <main className="persona-page persona-page-skeleton" aria-label="正在加载人格管理控制台">
      <span className="skeleton-title" />
      <div className="persona-scope skeleton-scope">
        <span /><span /><span /><span /><span />
      </div>
      <div className="persona-layout">
        <div className="persona-panel persona-skeleton"><span /><span /><span className="tall" /></div>
        <div className="persona-panel persona-skeleton"><span className="wide" /><span className="tall" /></div>
        <div className="persona-panel persona-skeleton"><span /><span /><span className="tall" /></div>
      </div>
      <div className="persona-decision skeleton-decision" />
    </main>
  )
}
