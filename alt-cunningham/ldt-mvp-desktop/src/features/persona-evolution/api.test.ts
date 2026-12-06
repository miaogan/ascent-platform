import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { apiRequest } = vi.hoisted(() => ({ apiRequest: vi.fn() }))

vi.mock('../../api', () => {
  class ApiError extends Error {
    constructor(
      public status: number,
      message: string,
      public body?: unknown,
      public code = '',
    ) {
      super(message)
      this.name = 'ApiError'
    }
  }
  return { ApiError, apiRequest }
})

import {
  AmbiguousWriteError,
  READ_RETRY_DELAY_MS,
  READ_TIMEOUT_MS,
  ReadTimeoutError,
  isDraftBaseConflict,
  listVersions,
  publishDraft,
} from './api'
import { ApiError } from '../../api'

const scope = {
  persona_id: 'alt',
  team_id: '_default',
  profile: 'private' as const,
  shareable: false,
}

function hangingRequest(signal?: AbortSignal | null): Promise<never> {
  return new Promise((_resolve, reject) => {
    const abort = () => reject(new DOMException('Aborted', 'AbortError'))
    if (signal?.aborted) abort()
    else signal?.addEventListener('abort', abort, { once: true })
  })
}

describe('persona evolution transport', () => {
  beforeEach(() => {
    apiRequest.mockReset()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('retries reads once only for network errors and 502/503/504', async () => {
    const controller = new AbortController()
    for (const status of [502, 503, 504]) {
      apiRequest.mockReset()
      apiRequest
        .mockRejectedValueOnce(new ApiError(status, 'temporarily unavailable'))
        .mockResolvedValueOnce({ versions: [], count: 0 })
      await expect(listVersions(scope, controller.signal)).resolves.toEqual({
        versions: [],
        count: 0,
      })
      expect(apiRequest).toHaveBeenCalledTimes(2)
    }

    for (const status of [403, 404, 422]) {
      apiRequest.mockReset()
      apiRequest.mockRejectedValue(new ApiError(status, 'not retryable'))
      await expect(listVersions(scope, controller.signal))
        .rejects.toMatchObject({ status })
      expect(apiRequest).toHaveBeenCalledTimes(1)
    }

    apiRequest.mockReset()
    apiRequest
      .mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValueOnce({ versions: [], count: 0 })
    await expect(listVersions(scope, controller.signal)).resolves.toEqual({
      versions: [],
      count: 0,
    })
    expect(apiRequest).toHaveBeenCalledTimes(2)
  })

  it('never retries an ambiguous write and keeps 4xx actionable', async () => {
    apiRequest.mockRejectedValueOnce(new ApiError(500, 'server failed'))
    const controller = new AbortController()
    await expect(publishDraft(scope, 'draft-1', 'note', controller.signal))
      .rejects.toBeInstanceOf(AmbiguousWriteError)
    expect(apiRequest).toHaveBeenCalledTimes(1)

    apiRequest.mockReset()
    apiRequest.mockRejectedValueOnce(new ApiError(
      400,
      'active persona changed after draft creation',
    ))
    await expect(publishDraft(scope, 'draft-1', 'note', controller.signal))
      .rejects.toMatchObject({ status: 400 })
    expect(apiRequest).toHaveBeenCalledTimes(1)
  })

  it('aborts a hung read and retries it exactly once when the retry succeeds', async () => {
    vi.useFakeTimers()
    apiRequest
      .mockImplementationOnce((_path, options) => hangingRequest(options?.signal))
      .mockResolvedValueOnce({ versions: [], count: 0 })
    const controller = new AbortController()
    const result = listVersions(scope, controller.signal)

    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS)
    expect(apiRequest).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(READ_RETRY_DELAY_MS)

    await expect(result).resolves.toEqual({ versions: [], count: 0 })
    expect(apiRequest).toHaveBeenCalledTimes(2)
  })

  it('stops after one automatic retry when every read deadline expires', async () => {
    vi.useFakeTimers()
    apiRequest.mockImplementation((_path, options) => hangingRequest(options?.signal))
    const controller = new AbortController()
    const result = listVersions(scope, controller.signal).catch((error) => error)

    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS)
    expect(apiRequest).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(READ_RETRY_DELAY_MS)
    expect(apiRequest).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(READ_TIMEOUT_MS)

    await expect(result).resolves.toBeInstanceOf(ReadTimeoutError)
    expect(apiRequest).toHaveBeenCalledTimes(2)
  })

  it('keeps an external cancellation distinct from a read timeout', async () => {
    apiRequest.mockImplementation((_path, options) => hangingRequest(options?.signal))
    const controller = new AbortController()
    const result = listVersions(scope, controller.signal).catch((error) => error)

    controller.abort()

    await expect(result).resolves.toMatchObject({ name: 'AbortError' })
    expect(apiRequest).toHaveBeenCalledTimes(1)
  })

  it('recognizes structured and legacy stale-draft errors', () => {
    expect(isDraftBaseConflict(new ApiError(400, 'conflict', null, 'DRAFT_BASE_STALE'))).toBe(true)
    expect(isDraftBaseConflict(new ApiError(
      400,
      'active persona changed after draft creation',
    ))).toBe(true)
    expect(isDraftBaseConflict(new ApiError(400, 'validation failed'))).toBe(false)
  })
})
