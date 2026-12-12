// 共享音色适配页：数字人只读取、绑定和试听 NexusFlow 稳定 Profile/版本 ID。

import { useCallback, useEffect, useState } from 'react'
import { showToast } from '../components/Toast'
import { isMockMode } from '../api'

interface VoiceModel {
  model_id: string
  account_id: string
  persona_id?: string | null
  project_id?: string
  name: string
  description: string
  state: string
  base_engine: string
  train_mode: string
  ref_text?: string
  train_meta: {
    voice_profile_id?: string
    reference_asset_id?: string
    [key: string]: unknown
  }
}

interface WhoAmI {
  account: string
  role: string
}

const DEMO_MODELS: VoiceModel[] = [
  {
    model_id: 'shared-demo-version',
    account_id: 'demo',
    persona_id: 'demo-persona',
    name: '共享音色演示',
    description: 'NexusFlow VoxCPM2 稳定版本演示',
    state: 'published',
    base_engine: 'voxcpm2',
    train_mode: 'shared',
    train_meta: { voice_profile_id: 'shared-demo-profile' },
  },
]

async function apiRequest(path: string, opts?: RequestInit): Promise<Response> {
  const candidates = [location.origin + '/api', 'http://127.0.0.1:8766', 'http://127.0.0.1:8000']
  const token = sessionStorage.getItem('ldt_token') || ''
  const headers = { ...(opts?.headers || {}), 'X-Session-Token': token }
  for (const base of candidates) {
    try {
      const health = await fetch(base + '/health', { cache: 'no-store' })
      if (health.ok) return fetch(base + path, { ...opts, headers })
    } catch {
      // Try the next local API origin.
    }
  }
  return fetch('/api' + path, { ...opts, headers })
}

export default function VoiceModelPage(props?: {
  embedded?: boolean
  initialPersonaFilter?: { persona_id: string; name: string } | null
}) {
  const embedded = !!props?.embedded
  const mock = isMockMode()
  const [models, setModels] = useState<VoiceModel[]>(mock ? DEMO_MODELS : [])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [selected, setSelected] = useState<VoiceModel | null>(null)
  const [me, setMe] = useState<WhoAmI | null>(null)
  const [conn, setConn] = useState<boolean | null>(null)
  const [demoAudio, setDemoAudio] = useState<string | null>(null)
  const [personaFilter, setPersonaFilter] = useState(
    props?.initialPersonaFilter || null,
  )

  const loadMe = useCallback(async () => {
    if (mock) return
    try {
      const response = await apiRequest('/auth/whoami')
      const body = await response.json()
      if (response.ok) setMe({ account: body.account_id, role: body.role })
      setConn(true)
    } catch {
      setConn(false)
    }
  }, [mock])

  const loadList = useCallback(async () => {
    if (mock) return
    try {
      const query = personaFilter
        ? `?persona_id=${encodeURIComponent(personaFilter.persona_id)}`
        : ''
      const response = await apiRequest('/voice/model/list' + query)
      const body = await response.json()
      if (!response.ok) throw new Error(body.detail || '读取共享音色失败')
      setModels(body.models || [])
      setConn(true)
    } catch (error) {
      setConn(false)
      showToast(error instanceof Error ? error.message : '读取共享音色失败', true)
    }
  }, [mock, personaFilter])

  const loadDetail = useCallback(async (id: string) => {
    setDemoAudio(null)
    if (mock) {
      setSelected(models.find((item) => item.model_id === id) || null)
      return
    }
    try {
      const response = await apiRequest(`/voice/model/${encodeURIComponent(id)}`)
      const body = await response.json()
      if (!response.ok) throw new Error(body.detail || '读取共享音色失败')
      setSelected(body.model)
    } catch (error) {
      showToast(error instanceof Error ? error.message : '读取共享音色失败', true)
    }
  }, [mock, models])

  useEffect(() => {
    void loadMe()
    void loadList()
  }, [loadList, loadMe])

  useEffect(() => {
    if (selectedId) void loadDetail(selectedId)
    else setSelected(null)
  }, [loadDetail, selectedId])

  const listenDemo = async () => {
    if (!selectedId) return
    if (mock) {
      showToast('演示模式不生成真实音频，请登录后试听共享模型', true)
      return
    }
    try {
      const response = await apiRequest(
        `/voice/model/${encodeURIComponent(selectedId)}/demo`,
      )
      const body = await response.json()
      if (!response.ok) throw new Error(body.detail || '试听失败')
      setDemoAudio('data:audio/wav;base64,' + body.audio_b64)
    } catch (error) {
      showToast(error instanceof Error ? error.message : '试听失败', true)
    }
  }

  const isGuest = mock || me?.role === 'guest'
  const canOpenWorkbench = !mock && me?.role === 'admin'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      {!embedded && (
        <div className="page-header">
          <h2>共享音色</h2>
          <span className="sub">NexusFlow Profile / 版本 / 授权 / 审计</span>
          <span style={{ marginLeft: 'auto', color: conn === false ? 'var(--warn)' : 'var(--dim)' }}>
            {mock ? '访客演示' : conn === false ? '共享服务未连接' : me?.role || '…'}
          </span>
        </div>
      )}

      <div style={{
        margin: '12px 18px 0',
        padding: '10px 14px',
        borderRadius: 8,
        background: 'rgba(90,167,255,.06)',
        border: '1px solid rgba(90,167,255,.25)',
        fontSize: 12,
        lineHeight: 1.7,
      }}>
        数字人不再维护本地参考音、模型表或训练进程。新建、训练、发布、授权和审计统一在
        NexusFlow「语音工作台」完成；本页只展示已映射的稳定版本并供人格/IP 角色绑定。
        {canOpenWorkbench && (
          <>
            {' '}
            <a href="/admin/engine/voice-workbench">打开语音工作台 →</a>
          </>
        )}
      </div>

      {personaFilter && (
        <div style={{ margin: '10px 18px 0', fontSize: 12, color: 'var(--dim)' }}>
          只看人格：{personaFilter.name}
          <button
            className="btn"
            type="button"
            style={{ marginLeft: 8, padding: '2px 8px' }}
            onClick={() => setPersonaFilter(null)}
          >
            清除
          </button>
        </div>
      )}

      <div style={{
        flex: 1,
        display: 'grid',
        gridTemplateColumns: '320px 1fr',
        minHeight: 0,
        marginTop: 12,
      }}>
        <div style={{ borderRight: '1px solid var(--line)', overflowY: 'auto', padding: 14 }}>
          <h3 style={{ fontSize: 12, color: 'var(--dim)', letterSpacing: '.08em', margin: '0 0 12px' }}>
            已映射版本（{models.length}）
          </h3>
          {models.length === 0 && (
            <div style={{ color: 'var(--dim)', fontSize: 12, textAlign: 'center', padding: 20 }}>
              还没有共享音色版本。管理员可在 NexusFlow 语音工作台创建并发布。
            </div>
          )}
          {models.map((model) => (
            <button
              key={model.model_id}
              type="button"
              onClick={() => setSelectedId(model.model_id)}
              style={{
                display: 'block',
                width: '100%',
                textAlign: 'left',
                padding: '10px 12px',
                borderRadius: 8,
                marginBottom: 6,
                cursor: 'pointer',
                color: 'inherit',
                background: selectedId === model.model_id
                  ? 'rgba(90,167,255,.1)'
                  : 'var(--panel)',
                border: `1px solid ${selectedId === model.model_id
                  ? 'var(--accent)'
                  : 'var(--line)'}`,
              }}
            >
              <div style={{ fontWeight: 600 }}>{model.name}</div>
              <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4 }}>
                {model.base_engine} · {model.state}
              </div>
            </button>
          ))}
        </div>

        <div style={{ overflowY: 'auto', padding: 20 }}>
          {!selected && (
            <div style={{ color: 'var(--dim)', fontSize: 13 }}>
              选择一个共享音色版本查看 Profile、参考资产和产品绑定。
            </div>
          )}
          {selected && (
            <div style={{ maxWidth: 760 }}>
              <h3 style={{ margin: 0 }}>{selected.name}</h3>
              <p style={{ color: 'var(--dim)', fontSize: 12 }}>{selected.description}</p>
              <dl style={{ display: 'grid', gridTemplateColumns: '150px 1fr', gap: '8px 16px', fontSize: 13 }}>
                <dt style={{ color: 'var(--dim)' }}>模型版本 ID</dt>
                <dd style={{ margin: 0 }}><code>{selected.model_id}</code></dd>
                <dt style={{ color: 'var(--dim)' }}>Profile ID</dt>
                <dd style={{ margin: 0 }}><code>{selected.train_meta.voice_profile_id || '—'}</code></dd>
                <dt style={{ color: 'var(--dim)' }}>参考资产 ID</dt>
                <dd style={{ margin: 0 }}><code>{selected.train_meta.reference_asset_id || '—'}</code></dd>
                <dt style={{ color: 'var(--dim)' }}>人格</dt>
                <dd style={{ margin: 0 }}>{selected.persona_id || '—'}</dd>
                <dt style={{ color: 'var(--dim)' }}>作用域</dt>
                <dd style={{ margin: 0 }}>
                  account={selected.account_id || '—'} · project={selected.project_id || '—'}
                </dd>
                <dt style={{ color: 'var(--dim)' }}>引擎/状态</dt>
                <dd style={{ margin: 0 }}>{selected.base_engine} · {selected.state}</dd>
              </dl>

              <div style={{ marginTop: 20 }}>
                <button className="btn primary" type="button" onClick={listenDemo} disabled={mock}>
                  试听共享版本
                </button>
                {isGuest && (
                  <span style={{ marginLeft: 10, color: 'var(--dim)', fontSize: 12 }}>
                    访客只能试听已发布版本；所有推理仍由共享层授权。
                  </span>
                )}
              </div>
              {demoAudio && (
                <audio
                  controls
                  src={demoAudio}
                  style={{ display: 'block', width: '100%', marginTop: 16 }}
                >
                  <track kind="captions" src="data:text/vtt,WEBVTT" default />
                </audio>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
