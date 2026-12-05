import { beforeEach, describe, expect, it, vi } from 'vitest'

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

describe('persona evolution transport', () => {
  beforeEach(() => {
    apiRequest.mockReset()
  })

  it('retries reads once only for network errors and 502/503/504', async () => {
    apiRequest
      .mockRejectedValueOnce(new ApiError(503, 'temporarily unavailable'))
      .mockResolvedValueOnce({ versions: [], count: 0 })
    const controller = new AbortController()
    await expect(listVersions(scope, controller.signal)).resolves.toEqual({
      versions: [],
      count: 0,
    })
    expect(apiRequest).toHaveBeenCalledTimes(2)

    apiRequest.mockReset()
    apiRequest.mockRejectedValue(new ApiError(404, 'missing'))
    await expect(listVersions(scope, controller.signal)).rejects.toMatchObject({ status: 404 })
    expect(apiRequest).toHaveBeenCalledTimes(1)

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

  it('recognizes structured and legacy stale-draft errors', () => {
    expect(isDraftBaseConflict(new ApiError(400, 'conflict', null, 'DRAFT_BASE_STALE'))).toBe(true)
    expect(isDraftBaseConflict(new ApiError(
      400,
      'active persona changed after draft creation',
    ))).toBe(true)
    expect(isDraftBaseConflict(new ApiError(400, 'validation failed'))).toBe(false)
  })
})
