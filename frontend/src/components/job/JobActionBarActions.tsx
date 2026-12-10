import { useState } from 'react'
import { Button } from '@mui/material'
import type { JobActionBarProps } from './JobActionBar'
import { JobRerunDialog } from '../JobRerunDialog'
import { JobRunToDialog } from './JobRunToDialog'
import { JobAllMatchingRerunDialog } from './JobAllMatchingRerunDialog'
import {
  JobActionBarBatchButtons,
  JobRunToAction,
} from './JobActionBarBatchButtons'
import { JobBatchApprovalButtons } from './JobApprovalActionButton'
import { ConfirmDialog } from '../ConfirmDialog'
import type { ApprovalBatchKind } from '../../api/jobApprovalApi'
import {
  allMatchingActionDisabled,
  canApproveJob,
  canContinueJob,
  computeActionDisabled,
} from '../jobActionEligibility'
import styles from './JobActionBar.module.css'

type JobActionBarActionsProps = JobActionBarProps & { isBatch: boolean }

export function JobActionBarActions(props: JobActionBarActionsProps) {
  const {
    jobs,
    workspaceId,
    workflowDefinition,
    workflowNodesByKey,
    isBatch,
    loading = false,
    failureContext,
    allMatchingCount = null,
    onRerun,
    onRunTo,
    onContinue,
    onPackage,
    onClearPacked,
    onDelete,
    onPause,
    onResume,
    onApproval,
    onUpgradeWorkflow,
    onExitSelectMode,
    itemLabel = '任务',
  } = props
  const [rerunOpen, setRerunOpen] = useState(false)
  const [runToOpen, setRunToOpen] = useState(false)
  const [approval, setApproval] = useState<ApprovalBatchKind | null>(null)
  const allMatching = allMatchingCount != null
  const disabled = allMatching
    ? allMatchingActionDisabled(allMatchingCount, loading)
    : computeActionDisabled(jobs, loading)
  const approvalEligible = jobs.filter(canApproveJob).length
  const selectedCount = props.selectedCount ?? jobs.length
  const allMatchingJobsLoaded = props.allMatchingJobsLoaded === true
  const approvalDisabledReason = loading
    ? '批量操作进行中，请等待完成后再试。'
    : (!allMatching || allMatchingJobsLoaded) && selectedCount === 0
      ? '尚未选择任务，请先选择要审批的任务。'
      : (!allMatching || allMatchingJobsLoaded) && approvalEligible === 0
        ? '所选任务中没有待审批门，请调整筛选或重新选择。'
        : ''
  const handleRunTo = onRunTo ?? (() => {})

  return (
    <>
      <div className={styles.actions}>
        {isBatch && onApproval && (
          <JobBatchApprovalButtons
            reason={approvalDisabledReason}
            onApproval={setApproval}
          />
        )}
        {isBatch && (
          <JobActionBarBatchButtons
            allMatching={allMatching}
            allMatchingCount={allMatchingCount ?? 0}
            jobs={jobs}
            itemLabel={itemLabel}
            loading={loading}
            onUpgradeWorkflow={onUpgradeWorkflow}
            onPause={onPause}
            onResume={onResume}
          />
        )}
        <Button
          variant="outlined"
          onClick={() => setRerunOpen(true)}
          disabled={disabled.rerun}
        >
          重跑
        </Button>
        <JobRunToAction
          allMatching={allMatching}
          disabled={disabled.runTo}
          onOpen={() => setRunToOpen(true)}
        />
        {!isBatch && jobs.some((job) => canContinueJob(job)) && (
          <Button
            variant="outlined"
            onClick={onContinue}
            disabled={disabled.continue}
          >
            继续完整流程
          </Button>
        )}
        <Button
          variant="outlined"
          onClick={onPackage}
          disabled={disabled.package}
        >
          打包
        </Button>
        {onClearPacked && (
          <Button
            variant="outlined"
            onClick={onClearPacked}
            disabled={disabled.clearPacked}
          >
            清空打包状态
          </Button>
        )}
        <Button
          variant="outlined"
          color="error"
          onClick={onDelete}
          disabled={disabled.delete}
        >
          删除
        </Button>
        {isBatch && onExitSelectMode && (
          <Button variant="outlined" onClick={onExitSelectMode}>
            退出
          </Button>
        )}
      </div>

      {onApproval && (
        <ConfirmDialog
          open={approval !== null}
          title={approval === 'approve' ? '确认批量通过' : '确认批量终止'}
          confirmLabel={approval === 'approve' ? '确认通过' : '确认终止'}
          confirmColor={approval === 'reject' ? 'error' : 'primary'}
          busyLabel="提交中..."
          onClose={() => setApproval(null)}
          onConfirm={async () => {
            if (!approval) return
            await onApproval(approval)
            setApproval(null)
          }}
        >
          <p>
            {allMatching
              ? `${selectedCount === 0 ? '将按本次筛选条件' : `将对符合筛选条件的 ${selectedCount} 项`}请求批量${approval === 'approve' ? '通过' : '终止'}。`
              : `已选择 ${selectedCount} 项，预计执行 ${approvalEligible} 项、跳过 ${Math.max(0, selectedCount - approvalEligible)} 项。`}
            <br />
            {allMatching
              ? allMatchingJobsLoaded
                ? '筛选命中的任务已全部加载。'
                : '包含尚未加载的任务，将由服务端按本次选择的筛选条件处理。'
              : `${approval === 'approve' ? '通过' : '终止'}当前待审批门；`}
            {approval === 'approve'
              ? '实际执行和跳过数量以提交结果或任务中心为准；需要人工补充输入的审批门会跳过。'
              : '实际执行和跳过数量以提交结果或任务中心为准；需要人工补充输入的审批门仍可终止，非待审批或状态冲突的任务会逐项跳过。'}
          </p>
        </ConfirmDialog>
      )}

      {allMatching ? (
        <JobAllMatchingRerunDialog
          open={rerunOpen}
          count={allMatchingCount}
          jobs={jobs}
          workspaceId={workspaceId}
          workflowDefinition={workflowDefinition}
          workflowNodesByKey={workflowNodesByKey}
          onClose={() => setRerunOpen(false)}
          onConfirm={onRerun}
        />
      ) : (
        <JobRerunDialog
          open={rerunOpen}
          jobs={jobs}
          workflowDefinition={workflowDefinition}
          workflowNodesByKey={workflowNodesByKey}
          itemLabel={itemLabel}
          allowFailedNodeMode={isBatch}
          failureContext={failureContext}
          onClose={() => setRerunOpen(false)}
          onConfirm={onRerun}
        />
      )}
      <JobRunToDialog
        open={runToOpen}
        jobs={jobs}
        workflowDefinition={workflowDefinition}
        workflowNodesByKey={workflowNodesByKey}
        itemLabel={itemLabel}
        onClose={() => setRunToOpen(false)}
        onConfirm={handleRunTo}
      />
    </>
  )
}
