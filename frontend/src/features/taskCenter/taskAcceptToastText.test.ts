import { describe, expect, it } from 'vitest'
import { acceptedNoticeText } from './taskAcceptToastText'

describe('acceptedNoticeText', () => {
  it('keeps known batch operation totals', () => {
    expect(acceptedNoticeText({ itemsTotal: 1200 }, '通过审批')).toBe(
      '已受理 1,200 个任务，正在后台通过审批。'
    )
  })

  it('does not present a partial total as the full selection size', () => {
    expect(acceptedNoticeText({ itemsTotal: null }, '暂停')).toBe(
      '已受理筛选命中的任务，正在后台暂停。总数待确认。'
    )
  })

  it('preserves the existing run-batch wording', () => {
    expect(acceptedNoticeText({ itemsTotal: 10000 })).toBe(
      '已受理 10,000 个条目，正在后台创建。'
    )
  })
})
