import { useState } from 'react'
import { Button } from '@mui/material'
import type { JobActionBarProps } from './JobActionBar'
import { JobRerunDialog } from '../JobRerunDialog'
import { JobRunToDialog } from './JobRunToDialog'
import { JobAllMatchingRerunDialog } from './JobAllMatchingRerunDialog'
import { JobActionBarBatchButtons } from './JobActionBarBatchButtons'
import { buildBatchExecutionModel } from './jobBatchExecutionModel'
import { JobBatchApprovalButton } from './JobApprovalActionButton'
import { JobBatchApprovalDialog } from './JobBatchApprovalDialog'
import { JobActionBarMoreMenu } from './JobActionBarMoreMenu'
import { JobActionBarSingleActions } from './JobActionBarSingleActions'
import { JobLabelAction } from './JobLabelDialog'
import {
  allMatchingActionDisabled,
  canApproveJob,
  computeActionDisabled,
} from '../jobActionEligibility'
import styles from './JobActionBar.module.css'
import batchStyles from './JobActionBarBatch.module.css'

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
    itemLabel = '任务',
  } = props
  const [rerunOpen, setRerunOpen] = useState(false)
  const [runToOpen, setRunToOpen] = useState(false)
  const [approvalOpen, setApprovalOpen] = useState(false)
  const allMatching = allMatchingCount != null
  const disabled = allMatching
    ? allMatchingActionDisabled(allMatchingCount, loading)
    : computeActionDisabled(jobs, loading)
  const approvalEligible = jobs.filter(canApproveJob).length
  const selectedCount = props.selectedCount ?? jobs.length
  const allMatchingJobsLoaded = props.allMatchingJobsLoaded === true
  const selectionEligibilityKnown = allMatching
    ? allMatchingJobsLoaded
    : jobs.length === selectedCount
  const approvalDisabledReason = loading
    ? '批量操作进行中，请等待完成后再试。'
    : selectionEligibilityKnown && selectedCount === 0
      ? '尚未选择任务，请先选择要审批的任务。'
      : selectionEligibilityKnown && approvalEligible === 0
        ? '所选任务中没有待审批门，请调整筛选或重新选择。'
        : ''
  const executionModel = buildBatchExecutionModel({
    jobs,
    selectedCount,
    allMatching,
    allMatchingJobsLoaded: props.allMatchingJobsLoaded,
    allMatchingCountKnown: props.allMatchingCountKnown,
    loading,
  })
  const handleRunTo = onRunTo ?? (() => {})
  const hasExecutionAction = Boolean(onPause || onResume)

  return (
    <>
      <div
        className={`${styles.actions} ${isBatch ? batchStyles.batchActions : ''}`}
      >
        {isBatch && onApproval && (
          <JobBatchApprovalButton
            reason={approvalDisabledReason}
            onOpen={() => setApprovalOpen(true)}
          />
        )}
        {isBatch && (
          <JobActionBarBatchButtons
            model={executionModel}
            onPause={onPause}
            onResume={onResume}
          />
        )}
        <Button
          variant="outlined"
          className={batchStyles.mainAction}
          onClick={() => setRerunOpen(true)}
          disabled={disabled.rerun}
        >
          重跑
        </Button>
        {isBatch && (
          <JobLabelAction
            jobs={jobs}
            workspaceId={workspaceId}
            loading={loading}
            allMatching={allMatching}
          />
        )}
        {isBatch ? (
          <JobActionBarMoreMenu
            jobs={jobs}
            itemLabel={itemLabel}
            loading={loading}
            allMatching={allMatching}
            allMatchingCount={allMatchingCount ?? 0}
            allMatchingCountKnown={props.allMatchingCountKnown}
            allMatchingJobsLoaded={props.allMatchingJobsLoaded}
            selectedCount={selectedCount}
            disabled={disabled}
            onRunToOpen={() => setRunToOpen(true)}
            onPackage={onPackage}
            onClearPacked={onClearPacked}
            onDelete={onDelete}
            onUpgradeWorkflow={onUpgradeWorkflow}
          />
        ) : (
          <JobActionBarSingleActions
            jobs={jobs}
            disabled={disabled}
            onRunToOpen={() => setRunToOpen(true)}
            onContinue={onContinue}
            onPackage={onPackage}
            onClearPacked={onClearPacked}
            onDelete={onDelete}
          />
        )}
      </div>
      {isBatch && (onApproval || hasExecutionAction) && (
        <div
          id="job-batch-action-hint"
          className={batchStyles.actionHint}
          role="note"
        >
          {onApproval && approvalDisabledReason && (
            <span>{approvalDisabledReason}</span>
          )}
          {hasExecutionAction && <span>{executionModel.hint}</span>}
        </div>
      )}

      {onApproval && (
        <JobBatchApprovalDialog
          open={approvalOpen}
          selectedCount={selectedCount}
          approvalEligible={approvalEligible}
          allMatching={allMatching}
          selectionEligibilityKnown={selectionEligibilityKnown}
          allMatchingCountKnown={props.allMatchingCountKnown !== false}
          excludedCount={props.allMatchingExcludedCount ?? 0}
          onClose={() => setApprovalOpen(false)}
          onConfirm={onApproval}
        />
      )}

      {allMatching ? (
        <JobAllMatchingRerunDialog
          open={rerunOpen}
          count={allMatchingCount}
          countKnown={props.allMatchingCountKnown !== false}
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
