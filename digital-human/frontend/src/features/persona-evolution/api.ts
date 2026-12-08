import { ApiError, apiRequest } from '../../api'
import type {
  DraftListResponse,
  EvolutionEvidence,
  PersonaDraft,
  PersonaVersion,
  PublishResponse,
  RollbackResponse,
  ScopeSelection,
  VersionListResponse,
} from './types'

const RETRYABLE_READ_STATUSES = new Set([502, 503, 504])
const WRITE_TIMEOUT_MS = 20_000
export const READ_TIMEOUT_MS = 10_000
export const READ_RETRY_DELAY_MS = 250

export class ReadTimeoutError extends Error {
  constructor(public cause?: unknown) {
    super(`读请求超时（${READ_TIMEOUT_MS / 1000} 秒），自动重试已停止，请重新读取。`)
    this.name = 'ReadTimeoutError'
  }
}

export class AmbiguousWriteError extends Error {
  constructor(
    message: string,
    public cause: unknown,
    public code: 'timeout' | 'network' | 'server',
  ) {
    super(message)
    this.name = 'AmbiguousWriteError'
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === 'AbortError')
    || (error instanceof Error && error.name === 'AbortError')
  )
}

export function isRetryableReadError(error: unknown): boolean {
  if (isAbortError(error)) return false
  if (error instanceof ReadTimeoutError) return true
  if (!(error instanceof ApiError)) return true
  return RETRYABLE_READ_STATUSES.has(error.status)
}

function scopeQuery(scope: ScopeSelection): string {
  const query = new URLSearchParams({
    persona_id: scope.persona_id,
    team_id: scope.team_id,
    profile: scope.profile,
    shareable: String(scope.shareable),
  })
  return query.toString()
}

function abortError(): DOMException {
  return new DOMException('Aborted', 'AbortError')
}

function waitForReadRetry(signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.reject(abortError())
  return new Promise<void>((resolve, reject) => {
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }, READ_RETRY_DELAY_MS)
    const onAbort = () => {
      window.clearTimeout(timer)
      reject(abortError())
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

async function readOnce<T>(path: string, signal: AbortSignal): Promise<T> {
  if (signal.aborted) throw abortError()
  const controller = new AbortController()
  let timedOut = false
  let rejectCancellation: (reason: unknown) => void = () => undefined
  const cancelled = new Promise<never>((_resolve, reject) => {
    rejectCancellation = reject
  })
  const onAbort = () => {
    controller.abort()
    rejectCancellation(abortError())
  }
  signal.addEventListener('abort', onAbort, { once: true })
  let rejectDeadline: (reason: unknown) => void = () => undefined
  const deadline = new Promise<never>((_resolve, reject) => {
    rejectDeadline = reject
  })
  const timer = window.setTimeout(() => {
    timedOut = true
    controller.abort()
    rejectDeadline(new ReadTimeoutError())
  }, READ_TIMEOUT_MS)
  try {
    return await Promise.race([
      apiRequest<T>(path, { signal: controller.signal }),
      deadline,
      cancelled,
    ])
  } catch (error) {
    if (signal.aborted) throw abortError()
    if (timedOut) {
      throw error instanceof ReadTimeoutError ? error : new ReadTimeoutError(error)
    }
    throw error
  } finally {
    window.clearTimeout(timer)
    signal.removeEventListener('abort', onAbort)
  }
}

async function readWithRetry<T>(path: string, signal: AbortSignal): Promise<T> {
  try {
    return await readOnce<T>(path, signal)
  } catch (error) {
    if (signal.aborted || !isRetryableReadError(error)) throw error
    await waitForReadRetry(signal)
    return readOnce<T>(path, signal)
  }
}

async function writeOnce<T>(path: string, body: unknown, signal: AbortSignal): Promise<T> {
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError')
  const controller = new AbortController()
  let timedOut = false
  const timeout = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, WRITE_TIMEOUT_MS)
  const relayAbort = () => controller.abort()
  signal.addEventListener('abort', relayAbort, { once: true })
  try {
    return await apiRequest<T>(path, {
      method: 'POST',
      body: JSON.stringify(body),
      signal: controller.signal,
    })
  } catch (error) {
    if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
      throw error
    }
    if (timedOut) {
      throw new AmbiguousWriteError('写请求超时，服务端可能已经生效', error, 'timeout')
    }
    if (error instanceof ApiError && error.status >= 500) {
      throw new AmbiguousWriteError(error.message, error, 'server')
    }
    if (isAbortError(error) && signal.aborted) throw error
    throw new AmbiguousWriteError('连接中断，服务端可能已经生效', error, 'network')
  } finally {
    window.clearTimeout(timeout)
    signal.removeEventListener('abort', relayAbort)
  }
}

export function listVersions(scope: ScopeSelection, signal: AbortSignal) {
  return readWithRetry<VersionListResponse>(
    `/ascend/evolution/versions?${scopeQuery(scope)}`,
    signal,
  )
}

export function getVersion(
  scope: ScopeSelection,
  versionId: string,
  signal: AbortSignal,
) {
  return readWithRetry<PersonaVersion>(
    `/ascend/evolution/versions/${encodeURIComponent(versionId)}?${scopeQuery(scope)}`,
    signal,
  )
}

export function listDrafts(scope: ScopeSelection, signal: AbortSignal) {
  return readWithRetry<DraftListResponse>(
    `/ascend/evolution/drafts?${scopeQuery(scope)}`,
    signal,
  )
}

export function getDraft(
  scope: ScopeSelection,
  draftId: string,
  signal: AbortSignal,
) {
  return readWithRetry<PersonaDraft>(
    `/ascend/evolution/drafts/${encodeURIComponent(draftId)}?${scopeQuery(scope)}`,
    signal,
  )
}

export function getEvidence(
  scope: ScopeSelection,
  evidenceId: string,
  signal: AbortSignal,
) {
  return readWithRetry<EvolutionEvidence>(
    `/ascend/evolution/evidence/${encodeURIComponent(evidenceId)}?${scopeQuery(scope)}`,
    signal,
  )
}

export function publishDraft(
  scope: ScopeSelection,
  draftId: string,
  note: string,
  signal: AbortSignal,
) {
  return writeOnce<PublishResponse>(
    `/ascend/evolution/drafts/${encodeURIComponent(draftId)}/publish`,
    { ...scope, note },
    signal,
  )
}

export function rollbackVersion(
  scope: ScopeSelection,
  versionId: string,
  note: string,
  signal: AbortSignal,
) {
  return writeOnce<RollbackResponse>(
    `/ascend/evolution/versions/${encodeURIComponent(versionId)}/rollback`,
    { ...scope, note },
    signal,
  )
}

export function isDraftBaseConflict(error: unknown): boolean {
  if (!(error instanceof ApiError) || error.status !== 400) return false
  const code = error.code.toUpperCase()
  if (
    code.includes('STALE')
    || code.includes('BASE_CONFLICT')
    || code.includes('VERSION_CONFLICT')
    || code.includes('PERSONA_CHANGED')
  ) {
    return true
  }
  return /active persona changed after draft creation|baseline .*expired/i.test(error.message)
}

export function isAlreadyPublishedConflict(error: unknown): boolean {
  return error instanceof ApiError
    && error.status === 400
    && /only a draft can be published/i.test(error.message)
}
