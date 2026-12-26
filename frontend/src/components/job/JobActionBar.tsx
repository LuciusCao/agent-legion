import type { JobSummary, UpgradeMode } from '../../types'
import type { ApprovalBatchKind } from '../../api/jobApprovalApi'
import type { NodeCatalog } from '../../lib/nodeCatalog'
import type { FailureCategory } from '../../types/failureTypes'
import type { WorkflowNodesByKey } from '../JobRerunDialog'
import type { PackageCreationResult } from '../../hooks/packageCreation'
import type { FailureCategoryContext } from '../JobRerunDialog/useFailureCategories'
import { JobActionBarActions } from './JobActionBarActions'
import { JobActionBarBatchHeader } from './JobActionBarBatchHeader'
import styles from './JobActionBar.module.css'

export {
  canRerunJob,
  canPackageJob,
  canContinueJob,
} from '../jobActionEligibility'

export type JobActionBarFilter = {
  key: string
  label: string
  onClick: () => void
}

export type JobActionBarProps = {
  jobs: JobSummary[]
  selectedCount?: number
  workspaceId?: string
  workflowDefinition?: NodeCatalog | null
  workflowNodesByKey?: WorkflowNodesByKey | null
  mode?: 'batch' | 'single'
  loading?: boolean
  filters?: JobActionBarFilter[]
  onExitSelectMode?: () => void
  failureContext?: FailureCategoryContext
  /**
   * Selection count when the selection is filter-based ('allMatching'
   * mode); null/undefined means an explicit id selection. Filter-based
   * selections disable actions that need per-job client-side eligibility.
   */
  allMatchingCount?: number | null
  /** Null for explicit ids; false for unknown totals or unloaded matches. */
  allMatchingJobsLoaded?: boolean | null
  /** False when a filter selection has no authoritative frozen total yet. */
  allMatchingCountKnown?: boolean | null
  allMatchingExcludedCount?: number
  onRerun: (
    nodeKey: string | null,
    fromFailedNode?: boolean,
    jobIds?: string[],
    failureCategory?: FailureCategory
  ) => void
  onRunTo?: (targetKey: string, startKey?: string) => void | Promise<void>
  onContinue?: () => void | Promise<void>
  onPackage: (
    name?: string
  ) => PackageCreationResult | void | Promise<PackageCreationResult | void>
  onClearPacked?: () => void | Promise<void>
  onDelete: () => void | Promise<void>
  onPause?: () => void | Promise<void>
  onResume?: () => void | Promise<void>
  onApproval?: (
    kind: ApprovalBatchKind,
    note: string
  ) => void | Promise<unknown>
  onUpgradeWorkflow?: (
    jobIds?: string[],
    mode?: UpgradeMode
  ) => void | Promise<void>
  itemLabel?: string
}

export function JobActionBar(props: JobActionBarProps) {
  const { jobs, selectedCount, mode } = props
  const isBatch = (mode ?? (jobs.length > 1 ? 'batch' : 'single')) === 'batch'
  return (
    <div className={styles.actionBar} data-testid="job-action-bar">
      {isBatch && (
        <JobActionBarBatchHeader
          {...props}
          count={selectedCount ?? jobs.length}
        />
      )}
      <JobActionBarActions {...props} isBatch={isBatch} />
    </div>
  )
}
