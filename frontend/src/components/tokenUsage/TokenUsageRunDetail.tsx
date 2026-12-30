import { useRef, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { fetchRunTokenUsage } from '../../api/jobApi'
import { extraQueryKeys } from '../../lib/queryKeysExtra'
import { formatNumber } from '../../lib/formatters'
import type { NodeRun } from '../../types/jobTypes'
import type { RunUsage } from '../../types/tokenUsageTypes'
import { MaterialIcon } from '../MaterialIcon'
import { RunActionIcon, RunDetailsDialog } from '../job/RunDetailsDialog'
import styles from './TokenUsageRunDetail.module.css'

type TokenUsageRunDetailProps = { jobId: string; run: NodeRun }

function formatCost(value: number, currency: string): string {
  if (value === 0) return `${currency} 0.0000`
  if (value < 0.0001) return `${currency} <0.0001`
  return `${currency} ${value.toFixed(4)}`
}

export function TokenUsageRunDetail({ jobId, run }: TokenUsageRunDetailProps) {
  // run.status 进 key：状态翻转自动重取；重取期间保留旧数据（同原 useAsync）。
  const { data: response, isLoading: loading } = useQuery({
    queryKey: extraQueryKeys.runTokenUsage(jobId, run.id, run.status),
    queryFn: ({ signal }) => fetchRunTokenUsage(jobId, run.id, signal),
    placeholderData: keepPreviousData,
  })
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const usage = response?.usage ?? null

  return (
    <div className={styles.container}>
      <button
        ref={triggerRef}
        type="button"
        className={styles.trigger}
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
      >
        <RunActionIcon name="data_object" />
        Token
      </button>
      <RunDetailsDialog
        open={open}
        onClose={() => setOpen(false)}
        restoreFocusRef={triggerRef}
        title="Token 用量"
        contentClassName={styles.content}
      >
        {loading && !response ? (
          <p className={styles.empty}>Token 用量...</p>
        ) : !response || response.usage === null ? (
          <p className={styles.empty}>{response?.reason ?? '无 token 数据'}</p>
        ) : (
          <TokenUsageBreakdown usage={usage} />
        )}
      </RunDetailsDialog>
    </div>
  )
}

function TokenUsageBreakdown({ usage }: { usage: RunUsage | null }) {
  if (!usage) return <p className={styles.empty}>无 token 数据</p>

  const {
    provider,
    model,
    skill_version,
    message_count,
    input_tokens,
    output_tokens,
    cache_read_tokens,
    total_tokens,
    cost,
    is_complete,
  } = usage

  return (
    <div className={styles.breakdown}>
      {!is_complete && (
        <div className={styles.warningRow}>
          <MaterialIcon
            name="warning"
            className={styles.warningIcon}
            sx={{ fontSize: 14 }}
          />
          部分 token 数据可能不完整
        </div>
      )}
      <div className={styles.row}>
        <span className={styles.label}>Provider / Model</span>
        <span className={styles.value}>
          {provider || '未知'} / {model || '未知'}
        </span>
      </div>
      {skill_version && (
        <div className={styles.row}>
          <span className={styles.label}>Skill 版本</span>
          <span className={styles.value}>{skill_version}</span>
        </div>
      )}
      <div className={styles.row}>
        <span className={styles.label}>消息数</span>
        <span className={styles.value}>{message_count}</span>
      </div>
      <div className={styles.sectionTitle}>Token 明细</div>
      <div className={styles.grid}>
        <TokenMetric label="Input" value={input_tokens} />
        <TokenMetric label="Output" value={output_tokens} />
        <TokenMetric label="Cache read" value={cache_read_tokens} />
        <TokenMetric label="Total" value={total_tokens} highlight />
      </div>
      {cost && (
        <>
          <div className={styles.sectionTitle}>费用明细</div>
          <div className={styles.grid}>
            <CostMetric
              label="Input"
              value={cost.input}
              currency={cost.currency}
            />
            <CostMetric
              label="Output"
              value={cost.output}
              currency={cost.currency}
            />
            <CostMetric
              label="Cache read"
              value={cost.cache_read}
              currency={cost.currency}
            />
            <CostMetric
              label="Total"
              value={cost.total}
              currency={cost.currency}
              highlight
            />
          </div>
        </>
      )}
      {usage.pricing_missing && (
        <p className={styles.empty}>
          {provider || '未知'} / {model || '未知'} 缺少定价配置
        </p>
      )}
    </div>
  )
}

function TokenMetric({
  label,
  value,
  highlight,
}: {
  label: string
  value: number
  highlight?: boolean
}) {
  return (
    <div
      className={`${styles.metric} ${highlight ? styles.metricHighlight : ''}`}
    >
      <span className={styles.metricLabel}>{label}</span>
      <span className={styles.metricValue}>{formatNumber(value)}</span>
    </div>
  )
}

function CostMetric({
  label,
  value,
  currency,
  highlight,
}: {
  label: string
  value: number | null | undefined
  currency: string
  highlight?: boolean
}) {
  return (
    <div
      className={`${styles.metric} ${highlight ? styles.metricHighlight : ''}`}
    >
      <span className={styles.metricLabel}>{label}</span>
      <span className={styles.metricValue}>
        {typeof value === 'number' ? formatCost(value, currency) : '-'}
      </span>
    </div>
  )
}
