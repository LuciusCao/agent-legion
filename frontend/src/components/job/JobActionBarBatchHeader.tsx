import { Button } from '@mui/material'
import type { JobActionBarProps } from './JobActionBar'
import styles from './JobActionBarBatch.module.css'

type JobActionBarBatchHeaderProps = Pick<
  JobActionBarProps,
  | 'jobs'
  | 'filters'
  | 'onExitSelectMode'
  | 'allMatchingCount'
  | 'allMatchingJobsLoaded'
  | 'allMatchingCountKnown'
  | 'allMatchingExcludedCount'
> & { count: number }

export function JobActionBarBatchHeader({
  jobs,
  count,
  filters,
  onExitSelectMode,
  allMatchingCount,
  allMatchingJobsLoaded,
  allMatchingCountKnown,
  allMatchingExcludedCount,
}: JobActionBarBatchHeaderProps) {
  const allMatching = allMatchingCount != null
  const countKnown = !allMatching || allMatchingCountKnown !== false
  const scopeLabel = !allMatching
    ? jobs.length === count
      ? '逐项选择 · 所选任务均已加载'
      : '逐项选择 · 部分任务尚未加载'
    : !countKnown
      ? '筛选全选 · 总数待确认'
      : allMatchingJobsLoaded
        ? '筛选全选 · 命中任务已全部加载'
        : '筛选全选 · 含未加载任务'
  const exclusionLabel = allMatchingExcludedCount
    ? ` · 已排除 ${allMatchingExcludedCount} 项`
    : ''

  return (
    <div className={styles.batchHeader}>
      <div className={styles.selectionSummary}>
        <div className={styles.selectionLine}>
          <span className={styles.count}>
            {countKnown ? `已选择 ${count} 项` : '已选择筛选命中任务'}
          </span>
          {onExitSelectMode && (
            <Button variant="text" onClick={onExitSelectMode}>
              退出
            </Button>
          )}
        </div>
        <span className={styles.selectionMeta}>
          {scopeLabel}
          {exclusionLabel}
        </span>
      </div>
      {filters && filters.length > 0 && (
        <div className={styles.filters}>
          {filters.map((filter) => (
            <Button key={filter.key} variant="text" onClick={filter.onClick}>
              {filter.label}
            </Button>
          ))}
        </div>
      )}
    </div>
  )
}
