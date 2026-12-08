/**
 * 太傅浮层「当前页面」的显示标签。与后端 `services/taifu/policy.py::PAGES` 的
 * 页面白名单同源口径：这里只负责显示名，后端负责提示词上下文；两边都要覆盖
 * 真实存在的路由（含 `/leap`），否则该页面会显示成默认的「当前页面」。
 *
 * 独立成模块以便在 node 环境（vitest 无 jsdom）做纯函数回归测试。
 */
const PAGE_LABEL: Record<string, string> = {
  '/': '投卷',
  '/profile': '立传',
  '/interview': '召对',
  '/exam': '科考',
  '/report': '医案',
  '/history': '战绩',
  '/eval': '评鉴',
  '/polish': '修文',
  '/versions': '校勘',
  '/archive': '卷宗',
  '/leap': '跃迁',
  '/practice': '演武',
  '/pioneer': '先锋',
  '/guozijian': '国子监',
  '/search': '检索',
  '/learn': '学堂',
  '/settings': '典制',
}

/** 路径 → 中文页面名；未知路径回退到通用文案（不进提示词，仅本地显示）。 */
export function pageLabel(pathname: string): string {
  // 教程详情页 `/learn/<chapterId>` 归到「学堂」，不逐章列标签。
  if (pathname.startsWith('/learn/')) return '学堂'
  return PAGE_LABEL[pathname] ?? '当前页面'
}
