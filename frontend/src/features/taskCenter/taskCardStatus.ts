import type { TaskCardModel, TaskCardStatus } from './taskCardModel'

export const STATUS_LABEL: Record<TaskCardStatus, string> = {
  running: '进行中',
  planning: '准备中',
  awaiting: '待确认',
  queued: '排队中',
  paused: '已暂停',
  done: '已完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '已取消',
}

export const COUNT_PREFIX: Partial<Record<TaskCardStatus, string>> = {
  paused: '暂停前已处理',
  cancelled: '取消前已处理',
  failed: '失败前已处理',
}

export function taskCardActiveCounts(cards: TaskCardModel[]): {
  running: number
  queued: number
} {
  const running = cards.filter((card) =>
    isLiveTaskCardStatus(card.status)
  ).length
  return { running, queued: cards.length - running }
}

export function expansionCountLine(
  card: Pick<TaskCardModel, 'status' | 'total'>
): string | null {
  if (card.status === 'planning') return '正在准备条目，完成后需确认'
  if (card.status === 'awaiting') {
    return `共 ${card.total.toLocaleString()} 条 · 等待确认`
  }
  return null
}

export function isLiveTaskCardStatus(status: TaskCardStatus): boolean {
  return ['running', 'planning', 'awaiting', 'paused'].includes(status)
}

export function taskCardCssStatus(
  status: TaskCardStatus,
  selecting: boolean
): string {
  if (selecting) return 'selecting'
  if (status === 'awaiting') return 'partial'
  if (status === 'planning') return 'running'
  return status
}

export function runExpansionCardMeta(
  status: string
): { status: TaskCardStatus; title: string; subtitle: string } | null {
  if (status === 'planning') {
    return { status: 'planning', title: '批量展开', subtitle: '共享包' }
  }
  if (status === 'awaiting_confirmation') {
    return { status: 'awaiting', title: '批量展开', subtitle: '共享包' }
  }
  return null
}
