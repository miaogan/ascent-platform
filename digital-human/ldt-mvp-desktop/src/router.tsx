import { lazy, Suspense } from 'react'
import { createBrowserRouter } from 'react-router-dom'
import AppLayout from './layouts/AppLayout'
import { isLocalProfile } from './runtimeProfile'
import type { ComponentType } from 'react'

// 路由级代码分割：每个页面独立 chunk，首次只加载当前页。
// 12 个页面全静态 import 会让首包达到 ~520KB；切懒加载后首包只含布局 + 首页。
const HomePage = lazy(() => import('./pages/HomePage'))
const StatusPage = lazy(() => import('./pages/StatusPage'))
const GroupPage = lazy(() => import('./pages/GroupPage'))
const RoomPage = lazy(() => import('./pages/RoomPage'))
const MemoryPage = lazy(() => import('./pages/MemoryPage'))
const AscendPage = lazy(() => import('./pages/AscendPage'))
const PersonaWizardPage = lazy(() => import('./pages/PersonaWizardPage'))
const DemoPage = lazy(() => import('./pages/DemoPage'))
const QuickCasePage = lazy(() => import('./pages/QuickCasePage'))
const IpProjectPage = lazy(() => import('./pages/IpProjectPage'))
const SandboxPage = lazy(() => import('./pages/SandboxPage'))
const AutonomyPage = lazy(() => import('./pages/AutonomyPage'))
const CostPage = lazy(() => import('./pages/CostPage'))
const Vtuber2DPage = lazy(() => import('./pages/Vtuber2DPage'))
const ProposalPage = lazy(() => import('./pages/ProposalPage'))
const PersonaManagementRoute = lazy(
  () => import('./features/persona-evolution/PersonaManagementPage')
    .then((module) => ({ default: module.PersonaManagementRoute })),
)

// 懒加载期间的兜底：一个轻量占位，避免白屏。
function PageFallback() {
  return (
    <div style={{ padding: '48px 24px', textAlign: 'center', color: 'var(--dim)' }}>
      页面加载中…
    </div>
  )
}

function withSuspense(C: ComponentType) {
  return (
    <Suspense fallback={<PageFallback />}>
      <C />
    </Suspense>
  )
}

function LocalOnlyDemo() {
  if (!isLocalProfile()) {
    return (
      <div className="page-body">
        <div className="card">
          <h2 style={{ marginTop: 0 }}>仅本地验证</h2>
          <p>
            旧演示入口可能读取未公开的第三方角色、肖像、声音或本地模型，因此公开构建默认禁用。
          </p>
          <a href="/demo">返回公开绿色素材样例</a>
        </div>
      </div>
    )
  }
  return withSuspense(DemoPage)
}

// 未匹配路由：给一个明确提示，而不是黑屏（SPA fallback 会让所有 404 回 index.html，
// 没有这个路由，手输 /xxx 会命中 react-router 的 "No route matches"）。
function NotFound() {
  return (
    <div style={{ padding: '48px 24px', textAlign: 'center' }}>
      <h2 style={{ margin: '0 0 8px' }}>404 · 页面不存在</h2>
      <p style={{ color: 'var(--dim)' }}>地址写错了，或该页面已下线。</p>
      <a href="/" style={{ color: 'var(--accent)' }}>← 回首页</a>
    </div>
  )
}

// 路由异常兜底：渲染期错误别让整个应用白屏。
function RouteError() {
  return (
    <div style={{ padding: '48px 24px', textAlign: 'center' }}>
      <h2 style={{ margin: '0 0 8px' }}>页面出错了</h2>
      <p style={{ color: 'var(--dim)' }}>换个页面继续，或刷新重试。</p>
      <a href="/" style={{ color: 'var(--accent)' }}>← 回首页</a>
    </div>
  )
}

export const router = createBrowserRouter([
  {
    path: '/',
    element: <AppLayout />,
    errorElement: <RouteError />,
    children: [
      { index: true, element: withSuspense(HomePage) },
      { path: 'status', element: withSuspense(StatusPage) },
      { path: 'group', element: withSuspense(GroupPage) },
      { path: 'room', element: withSuspense(RoomPage) },
      { path: 'memory', element: withSuspense(MemoryPage) },
      { path: 'ascend', element: withSuspense(AscendPage) },
      // 人格创建向导：人设 → 形象 → 声音，三步可中断续填（N1）
      { path: 'persona-wizard', element: withSuspense(PersonaWizardPage) },
      // 明天档：人格提案的可见与裁决（worktree 隔离、合入可回滚）
      { path: 'proposals', element: withSuspense(ProposalPage) },
      // 人格版本管理：独立管理员控制台，发布与回滚均需人工确认
      { path: 'persona-management', element: withSuspense(PersonaManagementRoute) },
      // 演示台：五幕导览，按顺序验真实链路（拍片用，不替代各页面）
      { path: 'demo', element: withSuspense(QuickCasePage) },
      { path: 'demo/live', element: <LocalOnlyDemo /> },
      // IP 工厂：一台 IP → 多角色 → 六段草稿 → 校验 → 灌库（guest 一律 403）
      { path: 'ip', element: withSuspense(IpProjectPage) },
      // 明天沙箱 / 急停：提案→预审→终审；拉闸=人格只读降级（admin）
      { path: 'sandbox', element: withSuspense(SandboxPage) },
      // 点歌 / 情绪 / 语音试听 已于 2026-10-26 并入聊天室「控制台」tab——
      // 它们是直播中的操控，放在独立页签里等于"直播时切走了就没法用"。
      { path: 'autonomy', element: withSuspense(AutonomyPage) },
      { path: 'cost', element: withSuspense(CostPage) },
      { path: 'vtuber2d', element: withSuspense(Vtuber2DPage) },
      { path: '*', element: <NotFound /> },
    ],
  },
])
