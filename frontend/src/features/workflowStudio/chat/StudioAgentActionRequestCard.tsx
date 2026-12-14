import { useCallback, useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import CheckCircleOutlineOutlinedIcon from '@mui/icons-material/CheckCircleOutlineOutlined'
import ErrorOutlineOutlinedIcon from '@mui/icons-material/ErrorOutlineOutlined'
import LockOutlinedIcon from '@mui/icons-material/LockOutlined'
import PlayArrowOutlinedIcon from '@mui/icons-material/PlayArrowOutlined'
import RefreshOutlinedIcon from '@mui/icons-material/RefreshOutlined'
import ShareOutlinedIcon from '@mui/icons-material/ShareOutlined'
import {
  fetchStudioActionRequest,
  type StudioActionRequest,
  type StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import {
  actionConfirmationLabel,
  actionKindLabel,
  actionStatusLabel,
  actionStatusSubtitle,
  requestPreview,
} from './studioAgentActionRequests'
import { useStudioActionConfirmation } from './useStudioActionConfirmation'
import { useStudioActionCancellation } from './useStudioActionCancellation'
import { failureMessage } from './studioActionConfirmationErrors'
import { StudioAgentActionRequestDetails } from './StudioAgentActionRequestDetails'
import { StudioAgentConfirmationDialog } from './StudioAgentConfirmationDialog'
import { useStudioAuthoringReview } from './useStudioAuthoringReview'
import { StudioAgentRunItemsPreview } from './StudioAgentRunItemsPreview'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
import styles from './StudioAgentActionRequest.module.css'

export function StudioAgentActionRequestCard({
  initialRequest,
  homeWorkspaceId,
  sessionId,
}: {
  initialRequest: StudioActionRequest
  homeWorkspaceId: string
  sessionId: string
}) {
  const access = useStudioWorkspaceAccess()
  const queryKey = [
    'studio-action-request',
    sessionId,
    homeWorkspaceId,
    initialRequest.id,
  ]
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) =>
      fetchStudioActionRequest(homeWorkspaceId, initialRequest.id, signal),
    initialData: {
      request: initialRequest,
    } satisfies StudioActionRequestResponse,
    initialDataUpdatedAt: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: false,
    refetchInterval: (query) =>
      query.state.data?.request.status === 'confirming' ? 1000 : false,
  })
  const request = query.data?.request ?? initialRequest
  const authoringReview = useStudioAuthoringReview({
    request,
    homeWorkspaceId,
    sessionId,
  })
  const [previewValid, setPreviewValid] = useState(
    request.action.kind !== 'run_expansion_resume'
  )
  const preview = requestPreview(request)
  const hasAuthoritativeSnapshot =
    query.isSuccess && query.isFetchedAfterMount && !query.isError
  const canRequest =
    access.canRequest(request.target_workspace_id) &&
    hasAuthoritativeSnapshot &&
    !query.isError
  const canConfirm =
    (request.status === 'pending' || request.status === 'confirming') &&
    !authoringReview.open
  const requestErrorStatus = (query.error as { status?: unknown } | null)
    ?.status
  const refreshAccess = access.refresh
  useEffect(() => {
    if (requestErrorStatus === 403 || requestErrorStatus === 404) {
      void refreshAccess()
    }
  }, [requestErrorStatus, refreshAccess])
  const currentnessKey = `${sessionId}:${request.id}:${request.payload_hash}:${request.version}`
  const {
    busy: confirmBusy,
    closeDialog,
    confirm,
    confirmTriggerRef,
    dialogOpen,
    error,
    openDialog,
    restoreTriggerFocus,
    setError,
    stale,
    contentConflict,
  } = useStudioActionConfirmation({
    request,
    sessionId,
    currentnessKey,
    query,
    queryKey,
    access,
    canConfirm,
    canRequest: canRequest && !authoringReview.outdated,
    previewValid,
    hasAuthoritativeSnapshot,
  })
  const { cancel, cancelling } = useStudioActionCancellation({
    request,
    query,
    queryKey,
    access,
    canRequest,
    setError,
  })
  const busy = confirmBusy || cancelling
  const authoringOutdated = contentConflict || authoringReview.outdated
  const onPreviewValidation = useCallback((valid: boolean) => {
    setPreviewValid(valid)
  }, [])

  const shownError = error ?? (query.error ? failureMessage(query.error) : null)
  const terminal =
    request.status === 'cancelled' || request.status === 'expired'
  const tone = terminal
    ? 'neutral'
    : request.status === 'confirmed'
      ? 'success'
      : request.action.kind === 'run_expansion_resume'
        ? 'waiting'
        : 'pending'
  const HeadingIcon =
    request.status === 'confirmed'
      ? CheckCircleOutlineOutlinedIcon
      : request.action.kind === 'package_share_create'
        ? ShareOutlinedIcon
        : request.action.kind.includes('run')
          ? PlayArrowOutlinedIcon
          : LockOutlinedIcon
  return (
    <article
      className={`${styles.card} ${styles[tone]}`}
      aria-label={actionKindLabel(request)}
      data-request-id={request.id}
      data-request-status={request.status}
    >
      <div className={styles.heading}>
        <HeadingIcon fontSize="small" aria-hidden="true" />
        <div className={styles.headingMain}>
          <div className={styles.titleLine}>
            <span className={styles.title}>{actionKindLabel(request)}</span>
            <span className={`${styles.statusBadge} ${styles[tone]}`}>
              {actionStatusLabel(request)}
            </span>
          </div>
          <p className={styles.subtitle}>{actionStatusSubtitle(request)}</p>
        </div>
      </div>
      <StudioAgentActionRequestDetails
        request={request}
        homeWorkspaceId={homeWorkspaceId}
      />
      {preview &&
        (request.action.kind === 'run_expansion_resume' ||
          preview.awaitingResume) && (
          <StudioAgentRunItemsPreview
            homeWorkspaceId={homeWorkspaceId}
            targetWorkspaceId={request.target_workspace_id}
            runId={preview.runId}
            expectedTotal={preview.itemsTotal}
            expectedPlanningHash={preview.planningHash}
            required={request.action.kind === 'run_expansion_resume'}
            onValidationChange={onPreviewValidation}
          />
        )}
      {!hasAuthoritativeSnapshot && !query.isError && (
        <div className={styles.inlineInfo} role="status">
          正在读取最新内容与权限；读取完成前不能确认或取消。
        </div>
      )}
      {authoringOutdated && !terminal && (
        <div className={styles.inlineWarning} role="note">
          目标内容已更新，这份建议不能直接保存。请查看变更，并让 Agent
          根据最新内容重新提出。
        </div>
      )}
      {!canRequest && !terminal && (
        <div className={styles.inlineWarning} role="note">
          {access.roleFor(request.target_workspace_id) === 'viewer'
            ? '你在目标 Workspace 中仅可查看，不能执行或取消此操作。'
            : '当前无法访问目标 Workspace，不能执行或取消此操作。'}
        </div>
      )}
      {shownError && (
        <div className={styles.inlineError} role="alert">
          <ErrorOutlineOutlinedIcon fontSize="small" />
          <span>{shownError}</span>
        </div>
      )}
      <div className={styles.actions}>
        <span className={styles.actionNote}>
          {terminal
            ? '如需继续，请让 Agent 根据最新内容重新提出操作建议。'
            : authoringReview.isAuthoring
              ? '每项建议分别确认；保存与发布是分开的操作。'
              : '确认前会重新核对具体内容与当前权限。'}
        </span>
        {authoringReview.button({
          busy,
          disabled: access.activeConfirmationId !== null,
          onOpen: () => setError(null),
        })}
        <button
          type="button"
          className={styles.secondaryButton}
          disabled={busy || access.activeConfirmationId !== null}
          onClick={() => {
            setError(null)
            void query.refetch()
          }}
        >
          <RefreshOutlinedIcon fontSize="inherit" />
          重新读取
        </button>
        {request.status === 'pending' && (
          <button
            type="button"
            className={styles.dangerButton}
            disabled={
              !canRequest || busy || access.activeConfirmationId !== null
            }
            onClick={() => void cancel()}
          >
            {cancelling ? '取消中…' : '取消操作'}
          </button>
        )}
        {canConfirm && (
          <button
            ref={confirmTriggerRef}
            type="button"
            className={styles.primaryButton}
            disabled={
              !canRequest ||
              authoringOutdated ||
              busy ||
              access.activeConfirmationId !== null ||
              (request.action.kind === 'run_expansion_resume' && !previewValid)
            }
            onClick={() => void openDialog()}
          >
            {actionConfirmationLabel(request)}
          </button>
        )}
      </div>
      <StudioAgentConfirmationDialog
        request={request}
        homeWorkspaceId={homeWorkspaceId}
        open={dialogOpen}
        busy={confirmBusy}
        onClose={closeDialog}
        onConfirm={confirm}
        onRestoreFocus={restoreTriggerFocus}
        stale={stale}
      />
      {authoringReview.dialog}
    </article>
  )
}
