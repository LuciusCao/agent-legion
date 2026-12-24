import type { JobSummary, JobNodeSummary } from '../../types/jobTypes'

export function progressText(job: JobSummary): string {
  const completed = job.completed_nodes ?? 0
  const total = job.total_nodes ?? 0
  if (total <= 0) return '—'
  return `${completed}/${total}`
}

export function currentNodeSummary(
  job: JobSummary
): JobNodeSummary | undefined {
  const summaries = job.node_summaries ?? []

  if (summaries.length === 0 && (job.total_nodes ?? 0) > 0) {
    return {
      node_key: 'pending-start',
      label: '待调度',
      status: 'pending',
      error_message: '',
    }
  }

  if (job.active_node_key) {
    const found = summaries.find((n) => n.node_key === job.active_node_key)
    if (found) return found
  }

  const running = summaries.find((n) => n.status === 'running')
  if (running) return running

  // 缺省回退链与 server _job_summary 的 active_node_key 解析同序（#1277）：
  // failed 在 awaiting_approval 之前（与 scheduler 的 job 级状态推导一致，
  // 并行分支「一门一败」时指向失败节点）；awaiting_approval/ready 同属
  // 「执行面当前所在」——停在审批门或就绪待跑时当前节点是门/就绪节点
  // 本身，不能落到下游首个 pending。
  const failed = summaries.find((n) => n.status === 'failed')
  if (failed) return failed
  const awaitingApproval = summaries.find(
    (n) => n.status === 'awaiting_approval'
  )
  if (awaitingApproval) return awaitingApproval
  const ready = summaries.find((n) => n.status === 'ready')
  if (ready) return ready

  if (job.status === 'failed') {
    return (
      summaries.find((n) => n.status === 'stale') ??
      summaries[summaries.length - 1]
    )
  }
  if (job.status === 'completed') {
    const completed = summaries.filter((n) => n.status === 'completed')
    return completed[completed.length - 1] ?? summaries[summaries.length - 1]
  }

  return (
    summaries.find((n) => n.status === 'pending') ??
    summaries.find((n) => n.status === 'stale') ??
    summaries[0]
  )
}
