import { useMemo, useState } from 'react'
import { useParams } from 'react-router-dom'
import {
  selectFilterCounts,
  selectFilteredJobIds,
  useJobStore,
} from '../stores/jobStore'
import { useWorkspaceEvents } from '../hooks/useWorkspaceEvents'
import { useWorkspaceStats } from '../hooks/useWorkspaceStats'
import { useJobFilterRefetch } from '../hooks/useJobFilterRefetch'
import { useWorkspacePackageActions } from '../hooks/useWorkspacePackageActions'
import { useWorkspacePauseActions } from '../hooks/useWorkspacePauseActions'
import { useWorkspaceRerunActions } from '../hooks/useWorkspaceRerunActions'
import { useWorkspaceSelection } from '../hooks/useWorkspaceSelection'
import { useWorkspaceOnboardingSteps } from '../hooks/useWorkspaceOnboardingSteps'
import { useWorkflowNeedsWorker } from '../hooks/useWorkflowNeedsWorker'
import {
  anyFilterActive,
  shouldShowEmptyGuide,
} from '../lib/onboardingReadiness'
import { JobFilterBar } from '../components/job/JobFilterBar'
import { JobList } from '../components/job/JobList'
import { EmptyStateGuide } from '../components/EmptyStateGuide'
import { WorkerReadinessBanner } from '../components/WorkerReadinessBanner'
import { WorkspaceStreamStatus } from '../components/WorkspaceStreamStatus'
import {
  JobActionBar,
  type JobActionBarFilter,
} from '../components/job/JobActionBar'
import { BatchDeleteDialog } from '../components/BatchDeleteDialog'
import { WorkspacePackageHistoryDialog } from '../components/WorkspacePackageHistoryDialog'
import { useWorkflowDefinitionQuery } from '../hooks/useWorkflowDefinitionQuery'
import { toErrorMessage } from '../lib/queryError'
import styles from './WorkspaceMainPage.module.css'

export default function WorkspaceMainPage() {
  const { workspaceId } = useParams<{ workspaceId: string }>()
  const { data: workspaceStats } = useWorkspaceStats(workspaceId)
  // totalJobs 的 fallback 用 jobIds 长度（快照未返回 total 时）。
  const jobIds = useJobStore((state) => state.jobIds)
  const filterConfig = useJobStore((state) => state.filterConfig)
  const setFilterConfig = useJobStore((state) => state.setFilterConfig)
  const selectAll = useJobStore((state) => state.selectAll)
  const selectFailed = useJobStore((state) => state.selectFailed)
  const selectUnpacked = useJobStore((state) => state.selectUnpacked)
  const clearSelection = useJobStore((state) => state.clearSelection)
  const batchDelete = useJobStore((state) => state.batchDelete)
  const filteredJobIds = useJobStore(selectFilteredJobIds)
  const selectMode = useJobStore((state) => state.selectMode)
  const toggleSelectMode = useJobStore((state) => state.toggleSelectMode)
  const batchRerunLoading = useJobStore((state) => state.batchRerunLoading)
  const batchPackageLoading = useJobStore((state) => state.batchPackageLoading)
  const batchClearPackedLoading = useJobStore(
    (state) => state.batchClearPackedLoading
  )
  const batchDeleteLoading = useJobStore(
    (state) => state.batchDeleteLoading || state.batchRunToLoading
  )
  const batchUpgradeWorkflowLoading = useJobStore(
    (state) => state.batchUpgradeWorkflowLoading
  )
  // #1183：jobsError 是引导页判定的输入（失败空态不渲染引导），错误行
  // 由 JobList 渲染。
  const jobsLoading = useJobStore((state) => state.isLoading)
  const jobsError = useJobStore((state) => state.listLoadError)

  useWorkspaceEvents(workspaceId)
  useJobFilterRefetch(workspaceId)

  const { data: workflowDefinitionData, error: workflowQueryError } =
    useWorkflowDefinitionQuery(workspaceId)
  const workflowDefinition = workflowDefinitionData ?? null
  const workflowError = toErrorMessage(workflowQueryError)

  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false)

  const filterCounts = useJobStore(selectFilterCounts)
  // 「等待中」排查横幅的输入：等待任务数（「是否需要 Worker」见下方
  // useWorkflowNeedsWorker）。
  const waitingCount =
    (workspaceStats?.job_stats?.queued ?? 0) +
    (workspaceStats?.job_stats?.pending ?? 0)
  const totalJobs = useJobStore((state) => state.totalJobs) ?? jobIds.length
  const filtersActive = anyFilterActive(filterConfig) || !!filterConfig.label
  const selection = useWorkspaceSelection()

  const workflowNodesByKey = useMemo(() => {
    if (!workflowDefinition) return {}
    return { [workflowDefinition.key]: workflowDefinition }
  }, [workflowDefinition])

  const filters: JobActionBarFilter[] = [
    { key: 'all', label: '全选', onClick: selectAll },
    { key: 'unpacked', label: '仅未打包', onClick: selectUnpacked },
    { key: 'failed', label: '仅失败', onClick: selectFailed },
    { key: 'clear', label: '取消选择', onClick: clearSelection },
  ]

  const { handleRerun, handleRunTo, failureContext } =
    useWorkspaceRerunActions(workspaceId)

  const pauseActions = useWorkspacePauseActions(workspaceId)

  const { handlePackage, handleClearPacked, handleUpgradeWorkflow } =
    useWorkspacePackageActions(workspaceId)

  const handleDeleteConfirm = async () => {
    if (!workspaceId) return
    await batchDelete(workspaceId)
    setDeleteDialogOpen(false)
  }

  // 全新 workspace（无 job 且无筛选）只显示分步引导，隐藏筛选栏与空列表；
  // workspaceStats 与 active revision 须先 settle，避免加载首帧闪现引导。
  // settle 探针用 workspace_id（stats 响应必含；workflow_key 字段已退役）。
  // 加载失败不显示引导（#1183），错误态由 JobList 呈现。
  const showEmptyGuide = shouldShowEmptyGuide({
    filteredJobIds,
    totalJobs,
    jobsLoading,
    jobsError,
    filtersActive,
    workflowKey: workspaceStats?.workspace_id,
    workflowDefinitionLoaded: workflowDefinitionData !== undefined,
  })

  const emptyStateSteps = useWorkspaceOnboardingSteps(
    workspaceId,
    workflowDefinition,
    showEmptyGuide
  )
  // 横幅与引导共用同一判定（#875）：纯 code workflow 默认由 Host 本地执行，
  // 实例纯远程（code_capacity=0）时 code 节点同样要 Worker。
  const workerNeeds = useWorkflowNeedsWorker(workflowDefinition, {
    enabled: !showEmptyGuide && waitingCount > 0,
    whenNoWorkflow: false,
  })

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: 16,
        height: '100%',
      }}
    >
      {selectMode && (
        <>
          <JobActionBar
            jobs={selection.selectedJobs}
            selectedCount={selection.selectedCount}
            allMatchingCount={selection.allMatchingCount}
            allMatchingJobsLoaded={selection.allMatchingJobsLoaded}
            allMatchingCountKnown={selection.allMatchingCountKnown}
            allMatchingExcludedCount={selection.allMatchingExcludedCount}
            workspaceId={workspaceId}
            workflowDefinition={workflowDefinition}
            workflowNodesByKey={workflowNodesByKey}
            mode="batch"
            loading={
              batchRerunLoading ||
              batchPackageLoading ||
              batchClearPackedLoading ||
              batchDeleteLoading ||
              pauseActions.pauseLoading ||
              batchUpgradeWorkflowLoading
            }
            filters={filters}
            onExitSelectMode={toggleSelectMode}
            failureContext={failureContext}
            onRerun={handleRerun}
            onRunTo={handleRunTo}
            onPackage={handlePackage}
            onClearPacked={handleClearPacked}
            onDelete={() => setDeleteDialogOpen(true)}
            onPause={pauseActions.handlePause}
            onResume={pauseActions.handleResume}
            onApproval={pauseActions.handleApproval}
            onUpgradeWorkflow={handleUpgradeWorkflow}
          />
          <BatchDeleteDialog
            open={deleteDialogOpen}
            count={selection.selectedCount}
            countKnown={selection.allMatchingCountKnown}
            onClose={() => setDeleteDialogOpen(false)}
            onConfirm={handleDeleteConfirm}
          />
        </>
      )}

      {workflowError && (
        <p className={styles.error}>工作流定义加载失败：{workflowError}</p>
      )}

      {workspaceId && <WorkspaceStreamStatus workspaceId={workspaceId} />}

      {showEmptyGuide && (
        <section className={styles.section}>
          <EmptyStateGuide steps={emptyStateSteps} />
        </section>
      )}

      {!showEmptyGuide && (
        <>
          {workspaceId && (
            <WorkerReadinessBanner
              workspaceId={workspaceId}
              waitingCount={waitingCount}
              needs={workerNeeds}
            />
          )}
          <section>
            <JobFilterBar
              key={workspaceId}
              filterConfig={filterConfig}
              counts={filterCounts}
              workflowDefinition={workflowDefinition}
              onChange={setFilterConfig}
            />
          </section>

          <section className={styles.sectionFill}>
            {workspaceId ? <JobList workspaceId={workspaceId} /> : null}
          </section>
        </>
      )}

      {workspaceId && (
        <WorkspacePackageHistoryDialog workspaceId={workspaceId} />
      )}
    </div>
  )
}
