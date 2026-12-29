import type { JobNode } from '../../types/jobTypes'
import { formatDateTime } from '../../lib/formatters'
import { runStartedAtOrAfter } from '../../lib/jobRuns'
import styles from './JobProgressPanelMemo.module.css'
import {
  hasPublicMemoHit,
  JobProgressPanelMemoReuse,
  type MemoRun,
} from './JobProgressPanelRunActions'

export {
  hasPublicMemoHit,
  JobProgressPanelMemoReuse,
} from './JobProgressPanelRunActions'

type MemoEvent = NonNullable<JobNode['memo_event']>

function eventTime(event: MemoEvent) {
  return `最近记录：${formatDateTime(event.last_seen_at)}${event.occurrence_count > 1 ? ` · 同类 ${event.occurrence_count} 次` : ''}`
}

function MemoOperationalEvent({
  node,
  run,
}: {
  node: JobNode
  run: MemoRun | undefined
}) {
  const event = node.memo_event
  if (!event || hasPublicMemoHit(run)) return null
  const time = eventTime(event)
  if (event.event === 'memo_cache_store_failed') {
    if (
      event.node_run_id == null ||
      event.node_run_id !== run?.id ||
      node.status !== 'completed' ||
      run.status !== 'completed'
    ) {
      return null
    }
    return (
      <section
        className={`${styles.memoEvent} ${styles.memoEventError}`}
        role="alert"
      >
        <strong>真实执行完成 · 缓存写入失败</strong>
        <p>
          {time}（{event.reason}
          ）。本次缓存未刷新，旧缓存条目保留；节点产物完成与缓存写入结果分开呈现。
        </p>
      </section>
    )
  }
  if (event.event === 'memo_cache_publication_unknown') {
    return (
      <section className={`${styles.memoEvent} ${styles.memoEventWarning}`}>
        <strong>缓存发布结果未知</strong>
        <p>
          {time}（{event.reason}
          ）。可能已提交或已回滚，请刷新核对；不能据此判定缓存命中或持续等待状态。
        </p>
      </section>
    )
  }
  if (event.event === 'memo_cache_defer') {
    if (runStartedAtOrAfter(run, event.last_seen_at)) return null
    return (
      <section className={`${styles.memoEvent} ${styles.memoEventWarning}`}>
        <strong>缓存状态未知 · 本次查询已延后</strong>
        <p>
          {time}（{event.reason}
          ）。本次未真实执行、未写缓存，等待存储恢复后的后续重试；这不是持久的延后状态。
        </p>
        {event.node_execution_started === false && (
          <p className={styles.memoZeroExecution}>
            真实执行 0 · Worker {event.worker_claim_count ?? '—'} · 沙箱{' '}
            {event.sandbox_start_count ?? '—'} · 业务外部 HTTP{' '}
            {event.business_external_http_count ?? '—'}
          </p>
        )}
      </section>
    )
  }
  return (
    <section className={styles.memoEvent}>
      <strong>确定 miss · 本次未复用旧产物</strong>
      <p>
        {time}（{event.reason}
        ）。后续真实执行是否成功、缓存是否写入，以节点终态和后续事件为准。
      </p>
    </section>
  )
}

export function JobProgressPanelMemo({
  node,
  run,
}: {
  node: JobNode
  run: MemoRun | undefined
}) {
  if (hasPublicMemoHit(run)) return <JobProgressPanelMemoReuse run={run!} />
  return <MemoOperationalEvent node={node} run={run} />
}
