// 导航的单一事实源：侧栏（AppLayout）与首页卡片（HomePage）共用。
//
// 为什么要抽出来：两边原来各写一份路径清单。侧栏按 adminOnly 过滤，首页不过滤，
// 于是低权限用户在首页能看到 Status / 造人等自己点不开的卡片；侧栏有 /autonomy，
// 首页漏了，那个页就像不存在。两份清单迟早漂移，所以合并到这里。
//
// label/icon 给侧栏用，name/desc/color 给首页卡片用——同一个页面的两种呈现，
// 不是两个页面。新增路由时只改这里 + router.tsx。

export interface NavItem {
  path: string
  label: string          // 侧栏短名
  name: string           // 首页卡片标题
  icon: string
  desc: string
  color: string
  adminOnly?: boolean
}

export interface NavGroup {
  label: string
  icon: string
  items: NavItem[]
}

export const NAV_GROUPS: NavGroup[] = [
  {
    label: '首页', icon: '◆',
    items: [
      { path: '/', label: '首页', name: '首页', icon: '◆', desc: '应用中心', color: '#fff' },
      { path: '/demo', label: '公开样例', name: '数字人快速案例', icon: '▲', desc: '原创人格 · 程序化形象 · 自托管 Kokoro 语音', color: '#a3e635' },
      { path: '/autonomy', label: '自主', name: '自主心跳', icon: '☾', desc: '后台人格 · 定时自省 · 主动开口', color: '#68d8d6' },
      { path: '/status', label: '状态', name: '系统状态', icon: '◉', desc: '体检报告 · 子系统健康', color: '#4ade80', adminOnly: true },
    ],
  },
  {
    label: '玩', icon: '●',
    items: [
      { path: '/group', label: '讨论组', name: '讨论组', icon: '◇', desc: '跨 IP 多人格一桌聊', color: '#8a5cf6' },
      { path: '/room', label: '聊天室', name: '大肥鱼聊天室', icon: '○', desc: '多人弹幕 · 互动玩法', color: '#5aa7ff' },
      // 点歌 / 情绪 / 语音试听 → 聊天室「控制台」tab（2026-10-26）
      { path: '/vtuber2d', label: '2D', name: '2D 虚拟主播', icon: '△', desc: 'Canvas · 零依赖', color: '#ff8fa3' },
    ],
  },
  {
    label: '管', icon: '◎',
    items: [
      { path: '/memory', label: '记忆', name: '记忆浏览器', icon: '□', desc: '三层记忆 · 检索回放', color: '#fbbf24' },
      { path: '/ascend', label: '飞升', name: '飞升流水线', icon: '▲', desc: '已飞升角色 · 团队 · 音色 · 下台', color: '#ff6b6b' },
      { path: '/persona-wizard', label: '造人', name: '人格创建向导', icon: '✦', desc: '人设 → 形象 → 声音 · 可续填', color: '#fb923c', adminOnly: true },
      { path: '/persona-management', label: '人格管理', name: '人格变更发布控制台', icon: '◫', desc: '版本台账 · 证据审阅 · 人工发布 · 追加回滚', color: '#e879f9', adminOnly: true },
      { path: '/ip', label: 'IP 集', name: 'IP 项目集', icon: '▣', desc: '一台 IP · 多角色 · 灌库', color: '#7dd3fc' },
      { path: '/sandbox', label: '沙箱', name: '明天沙箱', icon: '◐', desc: '提案预审 · 终审 · 全局急停', color: '#c084fc' },
      // 代码提案：人格在 worktree 里改项目，这里裁决合入/丢弃（admin）
      { path: '/proposals', label: '提案', name: '代码提案', icon: '⌘', desc: '人格改代码 · 门禁 · 预审 · 合入', color: '#a78bfa', adminOnly: true },
      { path: '/cost', label: '成本', name: '成本计算器', icon: '¥', desc: '云 vs 本地成本对比', color: '#f4d35e', adminOnly: true },
    ],
  },
]

/** 首页卡片用：拍平 + 去掉首页自身。权限过滤由调用方按 adminOnly 做。 */
export const HOME_MODULES: NavItem[] = NAV_GROUPS.flatMap(g => g.items)
  .filter(it => it.path !== '/')
