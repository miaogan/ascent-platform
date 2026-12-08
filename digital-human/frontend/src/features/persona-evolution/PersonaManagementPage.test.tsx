import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const {
  whoami,
  listPersonas,
  listTeams,
  featureApi,
} = vi.hoisted(() => ({
  whoami: vi.fn(),
  listPersonas: vi.fn(),
  listTeams: vi.fn(),
  featureApi: {
    AmbiguousWriteError: class AmbiguousWriteError extends Error {},
    ReadTimeoutError: class ReadTimeoutError extends Error {},
    getDraft: vi.fn(),
    getEvidence: vi.fn(),
    getVersion: vi.fn(),
    isAlreadyPublishedConflict: vi.fn(() => false),
    isDraftBaseConflict: vi.fn(() => false),
    listDrafts: vi.fn(),
    listVersions: vi.fn(),
    publishDraft: vi.fn(),
    rollbackVersion: vi.fn(),
  },
}))

vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>()
  return { ...actual, whoami, listPersonas, listTeams }
})

vi.mock('./api', () => featureApi)

import PersonaManagementPage from './PersonaManagementPage'
import type { PersonaDraft, PersonaVersion } from './types'
import { ApiError } from '../../api'

function version(): PersonaVersion {
  return {
    version_id: 'ver-1',
    version_no: 1,
    status: 'published',
    scope: {
      tenant_id: 'tenant-a',
      account_id: 'admin',
      persona_id: 'alt',
      team_id: '_default',
      profile: 'private',
      shareable: false,
    },
    six_sections: {
      identity: { name: 'Alt', self_description: 'Sourced persona' },
      voice: { base_tone: 'calm' },
      values: ['provenance'],
      boundaries: { never_claim_human: true },
      memory_policy: { remember: [] },
      profiles: { private: { openness: 0.4 } },
    },
    source_evidence: [{
      evidence_id: 'evd-1:1',
      category: 'values',
      quote: 'I value provenance.',
      confidence: 0.91,
      source: { title: 'Interview', task_id: 'task-1', chunk_id: 'chunk-1' },
    }],
    core_memories: [],
    self_narrative: '',
    created_at: 1,
    created_by: 'admin',
    sha256: 'abc123',
  }
}

function draft(): PersonaDraft {
  return {
    draft_id: 'drf-1',
    scope: version().scope,
    evidence_id: 'evd-1',
    status: 'draft',
    base_sha256: 'base',
    old_yaml: 'identity:\n  self_description: Before\n',
    new_yaml: 'identity:\n  self_description: After\n',
    six_sections: version().six_sections,
    diff: '--- active\n+++ proposed\n-  self_description: Before\n+  self_description: After',
    source_evidence: version().source_evidence,
    core_memories: [],
    self_narrative: 'Narrative',
    created_at: 2,
    created_by: 'admin',
  }
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location">{location.search}</output>
}

function renderPage(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <PersonaManagementPage />
      <LocationProbe />
    </MemoryRouter>,
  )
}

async function confirmPublish(note = 'approved for controlled release') {
  fireEvent.click(screen.getByRole('button', { name: '发布此草稿' }))
  const dialog = await screen.findByRole('dialog')
  fireEvent.change(within(dialog).getByRole('textbox', { name: /操作说明/ }), {
    target: { value: note },
  })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认并提交' }))
  return dialog
}

describe('PersonaManagementPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    whoami.mockResolvedValue({
      account_id: 'admin',
      role: 'admin',
      authenticated: true,
      has_token: true,
      token_valid: true,
    })
    listPersonas.mockResolvedValue({ personas: ['alt'], active: 'alt' })
    listTeams.mockResolvedValue({ teams: { _default: ['alt'] } })
    featureApi.listVersions.mockResolvedValue({ versions: [version()], count: 1 })
    featureApi.listDrafts.mockResolvedValue({ drafts: [draft()], count: 1 })
    featureApi.getVersion.mockResolvedValue(version())
    featureApi.getDraft.mockResolvedValue(draft())
    featureApi.getEvidence.mockResolvedValue({
      evidence_id: 'evd-1',
      scope: version().scope,
      material_id: 'mat-1',
      categories: ['values'],
      status: 'ready',
      items: version().source_evidence,
      created_at: 1,
    })
  })

  it('fails closed for a non-admin without issuing evolution requests', async () => {
    whoami.mockResolvedValue({
      account_id: 'member',
      role: 'member',
      authenticated: true,
      has_token: true,
      token_valid: true,
    })
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false')
    expect(await screen.findByRole('heading', { name: '没有管理人格的权限' })).toBeInTheDocument()
    expect(featureApi.listVersions).not.toHaveBeenCalled()
    expect(featureApi.listDrafts).not.toHaveBeenCalled()
  })

  // 这两个用例都要等一串异步 mock 结算后才能断言，CI runner 比本地慢，
  // 默认 1000ms 会偶发超时（曾出现「找不到 /草稿审阅/」与「找不到 /深链接已不存在/」）。
  // 显式放宽到 5000ms，失败时仍会报真实断言错误而不是超时。
  it('clears loaded business data when a refresh returns 403 after role revocation', async () => {
    featureApi.listVersions
      .mockResolvedValueOnce({ versions: [version()], count: 1 })
      .mockRejectedValueOnce(new ApiError(403, 'admin permission removed'))
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    await screen.findByRole('heading', { name: /草稿审阅/ }, { timeout: 5000 })
    fireEvent.click(screen.getByRole('button', { name: '刷新台账' }))
    expect(
      await screen.findByRole('heading', { name: '没有管理人格的权限' }, { timeout: 5000 }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /草稿审阅/ })).not.toBeInTheDocument()
  }, 10000)

  it('shapes the loading skeleton, then recovers a missing deep link without clearing the ledger', async () => {
    let resolveVersions: ((value: unknown) => void) | undefined
    featureApi.listVersions.mockReturnValueOnce(new Promise((resolve) => { resolveVersions = resolve }))
    const { ApiError } = await import('../../api')
    featureApi.getVersion.mockImplementation((_scope, id) =>
      id === 'missing'
        ? Promise.reject(new ApiError(404, 'missing'))
        : Promise.resolve(version())
    )
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&version=missing')
    resolveVersions?.({ versions: [version()], count: 1 })
    expect(await screen.findByText(/深链接已不存在/, {}, { timeout: 5000 })).toBeInTheDocument()
    expect(await screen.findByText('v1 · 版本详情', {}, { timeout: 5000 })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByTestId('location').textContent).toContain('version=ver-1')
    }, { timeout: 5000 })
    expect(featureApi.listVersions).toHaveBeenCalledTimes(1)
  }, 10000)

  it('keeps a content-shaped skeleton visible while the initial module request is slow', async () => {
    let resolvePersonas: ((value: unknown) => void) | undefined
    listPersonas.mockReturnValueOnce(new Promise((resolve) => { resolvePersonas = resolve }))
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false')
    expect(await screen.findByLabelText('正在加载人格管理控制台')).toBeInTheDocument()
    expect(featureApi.listVersions).not.toHaveBeenCalled()
    resolvePersonas?.({ personas: ['alt'], active: 'alt' })
    await screen.findByRole('heading', { name: '人格管理' })
  })

  it('preserves loaded data, marks stale, and disables writes after a refresh failure', async () => {
    featureApi.listVersions
      .mockResolvedValueOnce({ versions: [version()], count: 1 })
      .mockRejectedValueOnce(new featureApi.ReadTimeoutError('read timed out'))
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    expect(await screen.findByRole('heading', { name: /草稿审阅/ })).toBeInTheDocument()
    const publish = screen.getByRole('button', { name: '发布此草稿' })
    fireEvent.click(screen.getByRole('button', { name: '刷新台账' }))
    await waitFor(() => {
      expect(screen.getAllByText('stale').length).toBeGreaterThan(0)
      expect(publish).toBeDisabled()
    })
    expect(screen.getByText('read timed out')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /草稿审阅/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重新读取台账' }))
    await waitFor(() => {
      expect(screen.queryAllByText('stale')).toHaveLength(0)
      expect(publish).toBeEnabled()
    })
  })

  it('turns an initial read timeout into a persistent module error with manual reread', async () => {
    featureApi.listVersions.mockRejectedValueOnce(
      new featureApi.ReadTimeoutError('读请求超时（10 秒），自动重试已停止，请重新读取。'),
    )
    featureApi.listDrafts.mockRejectedValueOnce(
      new featureApi.ReadTimeoutError('读请求超时（10 秒），自动重试已停止，请重新读取。'),
    )
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false')

    expect(await screen.findByText(/读请求超时/)).toBeInTheDocument()
    expect(screen.queryByLabelText('正在加载人格管理控制台')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重新读取台账' }))
    expect(await screen.findByRole('heading', { name: /版本详情/ })).toBeInTheDocument()
    expect(screen.queryByText(/读请求超时/)).not.toBeInTheDocument()
  })

  it('keeps the diff and note while disabling publishing after a stale-base conflict', async () => {
    featureApi.isDraftBaseConflict.mockReturnValueOnce(true)
    featureApi.publishDraft.mockRejectedValueOnce(new ApiError(
      400,
      'active persona changed after draft creation',
    ))
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    await screen.findByRole('heading', { name: /草稿审阅/ })
    await confirmPublish('keep this review note')
    expect(await screen.findByText('草稿冲突')).toBeInTheDocument()
    expect(screen.getByText('keep this review note')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '发布已禁用 · conflict' })).toBeDisabled()
    expect(featureApi.publishDraft).toHaveBeenCalledTimes(1)
  })

  it('re-reads after an already-published conflict and selects the original version', async () => {
    featureApi.isAlreadyPublishedConflict.mockReturnValueOnce(true)
    featureApi.publishDraft.mockRejectedValueOnce(new ApiError(
      400,
      'only a draft can be published',
    ))
    featureApi.listDrafts
      .mockResolvedValueOnce({ drafts: [draft()], count: 1 })
      .mockResolvedValueOnce({
        drafts: [{ ...draft(), status: 'published', published_version_id: 'ver-1' }],
        count: 1,
      })
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    await screen.findByRole('heading', { name: /草稿审阅/ })
    await confirmPublish()
    expect((await screen.findAllByText(/草稿已经发布/)).length).toBeGreaterThan(0)
    expect(featureApi.publishDraft).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      expect(screen.getByTestId('location').textContent).toContain('version=ver-1')
    })
    expect(screen.queryByText('待审草稿')).not.toBeInTheDocument()
  })

  it('moves an ambiguous publish to recheck-only, then confirms one successful result', async () => {
    featureApi.publishDraft.mockRejectedValueOnce(
      new featureApi.AmbiguousWriteError('network interrupted'),
    )
    featureApi.listDrafts
      .mockResolvedValueOnce({ drafts: [draft()], count: 1 })
      .mockResolvedValueOnce({
        drafts: [{ ...draft(), status: 'published', published_version_id: 'ver-1' }],
        count: 1,
      })
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    await screen.findByRole('heading', { name: /草稿审阅/ })
    await confirmPublish('possibly applied')
    expect(await screen.findByText('操作结果尚未确认 · unknown')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '发布此草稿' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新核对' }))
    expect((await screen.findAllByText(/重新核对确认发布成功/)).length).toBeGreaterThan(0)
    expect(featureApi.publishDraft).toHaveBeenCalledTimes(1)
  })

  it('leaves an unresolved ambiguous publish in unknown with no ordinary retry', async () => {
    featureApi.publishDraft.mockRejectedValueOnce(
      new featureApi.AmbiguousWriteError('timeout'),
    )
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    await screen.findByRole('heading', { name: /草稿审阅/ })
    await confirmPublish('unresolved')
    await screen.findByText('操作结果尚未确认 · unknown')
    fireEvent.click(screen.getByRole('button', { name: '重新核对' }))
    expect(await screen.findByText(/仍没有匹配的发布结果/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重新核对' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重试发布' })).not.toBeInTheDocument()
    expect(featureApi.publishDraft).toHaveBeenCalledTimes(1)
  })

  it('reconciles an ambiguous rollback through a new matching rollback version', async () => {
    const target = version()
    const latest: PersonaVersion = {
      ...version(),
      version_id: 'ver-2',
      version_no: 2,
      status: 'published',
      base_version_id: 'ver-1',
      sha256: 'def456',
    }
    const rollback: PersonaVersion = {
      ...version(),
      version_id: 'ver-3',
      version_no: 3,
      status: 'rollback',
      base_version_id: 'ver-2',
      restored_version_id: 'ver-1',
      sha256: 'ghi789',
    }
    featureApi.listVersions
      .mockResolvedValueOnce({ versions: [latest, target], count: 2 })
      .mockResolvedValueOnce({ versions: [latest, target], count: 2 })
      .mockResolvedValueOnce({ versions: [rollback, latest, target], count: 3 })
    featureApi.listDrafts.mockResolvedValue({ drafts: [], count: 0 })
    featureApi.getVersion.mockImplementation((_scope, id) =>
      Promise.resolve(id === 'ver-2' ? latest : target)
    )
    featureApi.rollbackVersion.mockRejectedValueOnce(
      new featureApi.AmbiguousWriteError('connection lost'),
    )
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&version=ver-1')
    await screen.findByRole('heading', { name: 'v1 · 版本详情' })
    fireEvent.click(screen.getByRole('button', { name: '回滚到该版本' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByRole('textbox', { name: /操作说明/ }), {
      target: { value: 'restore baseline' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认并提交' }))
    await screen.findByText('操作结果尚未确认 · unknown')
    fireEvent.click(screen.getByRole('button', { name: '重新核对' }))
    expect((await screen.findAllByText(/重新核对确认回滚成功/)).length).toBeGreaterThan(0)
    expect(featureApi.rollbackVersion).toHaveBeenCalledTimes(1)
  })

  it('does not send a rollback when the ledger changed during confirmation', async () => {
    const target = version()
    const latest: PersonaVersion = {
      ...version(),
      version_id: 'ver-2',
      version_no: 2,
      status: 'published',
      sha256: 'def456',
    }
    const changed: PersonaVersion = {
      ...version(),
      version_id: 'ver-4',
      version_no: 4,
      status: 'published',
      sha256: 'changed',
    }
    featureApi.listVersions
      .mockResolvedValueOnce({ versions: [latest, target], count: 2 })
      .mockResolvedValueOnce({ versions: [changed, latest, target], count: 3 })
    featureApi.listDrafts.mockResolvedValue({ drafts: [], count: 0 })
    featureApi.getVersion.mockImplementation((_scope, id) =>
      Promise.resolve(id === 'ver-2' ? latest : target)
    )
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&version=ver-1')
    await screen.findByRole('heading', { name: 'v1 · 版本详情' })
    fireEvent.click(screen.getByRole('button', { name: '回滚到该版本' }))
    const dialog = await screen.findByRole('dialog')
    const note = within(dialog).getByRole('textbox', { name: /操作说明/ })
    fireEvent.change(note, { target: { value: 'must keep this note' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认并提交' }))
    expect(await within(dialog).findByText('台账已变化')).toBeInTheDocument()
    expect(note).toHaveValue('must keep this note')
    expect(within(dialog).getByRole('button', { name: '已核对变化，重新确认' })).toBeInTheDocument()
    expect(featureApi.rollbackVersion).not.toHaveBeenCalled()
  })

  it('asks before discarding an unsaved confirmation note', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    await screen.findByRole('heading', { name: /草稿审阅/ })
    fireEvent.click(screen.getByRole('button', { name: '发布此草稿' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByRole('textbox', { name: /操作说明/ }), {
      target: { value: 'unsaved' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: '关闭确认弹窗' }))
    expect(confirm).toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('suppresses a second write while the first publish is still in flight', async () => {
    featureApi.publishDraft.mockReturnValue(new Promise(() => undefined))
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false&draft=drf-1')
    await screen.findByRole('heading', { name: /草稿审阅/ })
    fireEvent.click(screen.getByRole('button', { name: '发布此草稿' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByRole('textbox', { name: /操作说明/ }), {
      target: { value: 'single submit' },
    })
    const confirm = within(dialog).getByRole('button', { name: '确认并提交' })
    fireEvent.click(confirm)
    fireEvent.click(confirm)
    await waitFor(() => expect(featureApi.publishDraft).toHaveBeenCalledTimes(1))
  })

  it('distinguishes a neutral 200 empty result from a network error', async () => {
    featureApi.listVersions.mockResolvedValueOnce({ versions: [], count: 0 })
    featureApi.listDrafts.mockResolvedValueOnce({ drafts: [], count: 0 })
    const first = renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false')
    expect(await screen.findByText('版本台账为空')).toBeInTheDocument()
    first.unmount()

    featureApi.listVersions.mockRejectedValueOnce(new Error('network down'))
    featureApi.listDrafts.mockResolvedValueOnce({ drafts: [], count: 0 })
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false')
    expect(await screen.findByText('network down')).toBeInTheDocument()
    expect(screen.queryByText('版本台账为空')).not.toBeInTheDocument()
  })

  it('discards a late response from the previous persona scope', async () => {
    let resolveAlt: ((value: unknown) => void) | undefined
    listPersonas.mockResolvedValue({ personas: ['alt', 'beta'], active: 'alt' })
    listTeams.mockResolvedValue({ teams: { _default: ['alt', 'beta'] } })
    featureApi.listVersions.mockImplementation((scope) =>
      scope.persona_id === 'alt'
        ? new Promise((resolve) => { resolveAlt = resolve })
        : Promise.resolve({
          versions: [{ ...version(), scope: { ...version().scope, persona_id: 'beta' } }],
          count: 1,
        })
    )
    featureApi.listDrafts.mockResolvedValue({ drafts: [], count: 0 })
    featureApi.getVersion.mockResolvedValue({
      ...version(),
      scope: { ...version().scope, persona_id: 'beta' },
    })
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false')
    await screen.findByRole('combobox', { name: '人格' })
    fireEvent.change(screen.getByRole('combobox', { name: '人格' }), {
      target: { value: 'beta' },
    })
    await waitFor(() => {
      expect(screen.getByText('persona_id: beta')).toBeInTheDocument()
    })
    resolveAlt?.({ versions: [{ ...version(), version_id: 'stale-alt' }], count: 1 })
    await waitFor(() => {
      expect(screen.queryByText('stale-alt')).not.toBeInTheDocument()
      expect(screen.getByText('persona_id: beta')).toBeInTheDocument()
    })
  })

  it('discards a late timeout error from the previous persona scope', async () => {
    let rejectAlt: ((reason: unknown) => void) | undefined
    listPersonas.mockResolvedValue({ personas: ['alt', 'beta'], active: 'alt' })
    listTeams.mockResolvedValue({ teams: { _default: ['alt', 'beta'] } })
    featureApi.listVersions.mockImplementation((scope) =>
      scope.persona_id === 'alt'
        ? new Promise((_resolve, reject) => { rejectAlt = reject })
        : Promise.resolve({
          versions: [{ ...version(), scope: { ...version().scope, persona_id: 'beta' } }],
          count: 1,
        })
    )
    featureApi.listDrafts.mockResolvedValue({ drafts: [], count: 0 })
    featureApi.getVersion.mockResolvedValue({
      ...version(),
      scope: { ...version().scope, persona_id: 'beta' },
    })
    renderPage('/persona-management?persona=alt&team=_default&profile=private&shareable=false')
    await screen.findByRole('combobox', { name: '人格' })
    fireEvent.change(screen.getByRole('combobox', { name: '人格' }), {
      target: { value: 'beta' },
    })
    await waitFor(() => {
      expect(screen.getByText('persona_id: beta')).toBeInTheDocument()
    })

    rejectAlt?.(new featureApi.ReadTimeoutError('late old-scope timeout'))
    await waitFor(() => {
      expect(screen.queryByText('late old-scope timeout')).not.toBeInTheDocument()
      expect(screen.getByText('persona_id: beta')).toBeInTheDocument()
    })
  })
})
