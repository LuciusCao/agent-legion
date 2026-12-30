import { useRef, useState } from 'react'
import type { NodeRun } from '../../types/jobTypes'
import memoStyles from './JobProgressPanelMemo.module.css'
import { RunActionIcon, RunDetailsDialog } from './RunDetailsDialog'

export type MemoRun = Pick<
  NodeRun,
  'id' | 'status' | 'started_at' | 'memo_reuse'
> & {
  runner?: string
}

export function hasPublicMemoHit(run: MemoRun | null | undefined): boolean {
  return run?.runner === 'memo_hit' && run.memo_reuse != null
}

function fingerprintSummary(value: string) {
  return value.length > 24 ? `${value.slice(0, 12)}…${value.slice(-12)}` : value
}

export function JobProgressPanelMemoReuse({ run }: { run: MemoRun }) {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  if (!hasPublicMemoHit(run)) return null
  const reuse = run.memo_reuse!
  const closeDialog = () => setOpen(false)
  return (
    <section className={memoStyles.memoDetails} aria-label="缓存复用结果">
      <button
        ref={triggerRef}
        type="button"
        className={memoStyles.memoHitStatus}
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
      >
        <RunActionIcon name="inventory_2" />
        缓存
      </button>
      <RunDetailsDialog
        open={open}
        onClose={closeDialog}
        restoreFocusRef={triggerRef}
        title="缓存命中详情"
        contentClassName={memoStyles.memoTraceBody}
      >
        <dl className={memoStyles.memoFacts}>
          <div>
            <dt>来源 Job</dt>
            <dd>
              <code title={reuse.source_job_id}>{reuse.source_job_id}</code>
            </dd>
          </div>
          <div>
            <dt>来源 node_run</dt>
            <dd>#{reuse.source_node_run_id}</dd>
          </div>
          <div>
            <dt>来源 generation</dt>
            <dd>{reuse.source_execution_generation}</dd>
          </div>
          <div>
            <dt>精确指纹</dt>
            <dd>
              <code title={reuse.fingerprint_hash}>
                SHA-256 {fingerprintSummary(reuse.fingerprint_hash)}
              </code>
            </dd>
          </div>
        </dl>
        <p className={memoStyles.memoCopy}>
          输入内容、code_hash
          与有效配置完全匹配；仅恢复权威产物。来源标识用于追溯，来源历史可能已删除。
        </p>
        <p className={memoStyles.memoZeroExecution}>
          本次未真实执行节点 · Runner: memo_hit · Worker{' '}
          {reuse.worker_claim_count} · 沙箱 {reuse.sandbox_start_count} ·
          业务外部 HTTP {reuse.business_external_http_count}
        </p>
      </RunDetailsDialog>
    </section>
  )
}
