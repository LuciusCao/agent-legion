import {
  estimateRemaining,
  formatDayTime,
  formatDuration,
  type TaskCardModel,
} from './taskCardModel'

export function footerLine(card: TaskCardModel, nowMs: number): string {
  const startedMs = card.startedAt ? Date.parse(card.startedAt) : null
  const finishedMs = card.finishedAt ? Date.parse(card.finishedAt) : null
  switch (card.status) {
    case 'planning':
      return '正在准备条目；可暂停或取消，准备完成后需确认'
    case 'awaiting':
      return '条目已准备好；确认预览后才开始创建任务'
    case 'running': {
      const elapsed = startedMs ? (nowMs - startedMs) / 1000 : 0
      if (card.selectionComplete === false) {
        return `已进行 ${formatDuration(elapsed)} · 总量确定后显示进度与预计剩余`
      }
      const eta = estimateRemaining(card.processed, card.total, elapsed)
      return `已进行 ${formatDuration(elapsed)}${eta ? ` · ${eta}` : ''}`
    }
    case 'paused':
      return card.selectionComplete === false
        ? '已暂停 · 已处理部分保留，选择发现也已挂起'
        : '已暂停 · 后台处理已挂起，已处理部分保留'
    case 'queued':
      return startedMs
        ? `等待 ${formatDuration((nowMs - startedMs) / 1000)}`
        : '排队等待中'
    case 'done':
    case 'partial': {
      const cost =
        startedMs && finishedMs
          ? `耗时 ${formatDuration((finishedMs - startedMs) / 1000)} · `
          : ''
      const when = card.finishedAt ? formatDayTime(card.finishedAt) : ''
      return `${cost}${when} ${card.status === 'done' ? '完成' : '结束'}`
    }
    case 'failed':
      return `${card.finishedAt ? formatDayTime(card.finishedAt) : ''} 中断`
    case 'cancelled':
      return `${card.finishedAt ? formatDayTime(card.finishedAt) : ''} 取消 · 已处理部分保留，不受影响`
  }
}

export function archiveLine(card: TaskCardModel): string {
  // 不署名：created_by 是提交者而非归档者，多操作者场景会署错名
  // （reviewer r1 P2-2）；archived_by 列属 follow-up，落地后再补归属。
  if (card.archiveSource === 'manual' && card.archivedAt) {
    return `${formatDayTime(card.archivedAt)} 手动归档`
  }
  // auto：归档时间 = 结束时间 + 7 天窗口（查询口径，不落列）。
  if (card.finishedAt) {
    const autoAt = new Date(Date.parse(card.finishedAt) + 7 * 86400000)
    return `${formatDayTime(autoAt.toISOString())} 自动归档（结束超过 7 天）`
  }
  return '自动归档（结束超过 7 天）'
}
