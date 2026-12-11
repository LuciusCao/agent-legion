import type { AcceptedNotice } from '../../stores/taskCenterStore'

export function acceptedNoticeText(
  notice: Pick<AcceptedNotice, 'itemsTotal' | 'preparing'>,
  opAction?: string
): string {
  const total = notice.itemsTotal
  if (opAction) {
    const items =
      total == null ? '筛选命中的任务' : ` ${total.toLocaleString()} 个任务`
    return `已受理${items}，正在后台${opAction}。${total == null ? '总数待确认。' : ''}`
  }
  if (notice.preparing) {
    return '运行已受理，正在准备条目；预览并确认后才会创建任务。'
  }
  return `已受理${total == null ? '' : ` ${total.toLocaleString()} `}个条目，正在后台创建。`
}
