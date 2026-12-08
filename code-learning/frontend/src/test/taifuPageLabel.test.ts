import { describe, expect, it } from 'vitest'

import { pageLabel } from '../lib/taifuPageLabel'

/**
 * r153：太傅「当前页面」标签覆盖真实路由。此前 `/leap` 缺映射会显示成
 * 「当前页面」，而后端 policy.PAGES 已把它加进提示词白名单——显示与上下文不一致。
 */
describe('太傅当前页面标签', () => {
  it('跃迁档案页显示「跃迁」（后端 PAGES 也有这一页）', () => {
    expect(pageLabel('/leap')).toBe('跃迁')
  })

  it('教程详情页归到「学堂」', () => {
    expect(pageLabel('/learn/sql-index')).toBe('学堂')
  })

  it('首页与已知页面有稳定中文名', () => {
    expect(pageLabel('/')).toBe('投卷')
    expect(pageLabel('/interview')).toBe('召对')
  })

  it('未知路径回退到通用文案', () => {
    expect(pageLabel('/some/new/page')).toBe('当前页面')
  })
})
