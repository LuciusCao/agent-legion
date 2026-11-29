import { useCallback, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import CheckCircleOutlineOutlinedIcon from '@mui/icons-material/CheckCircleOutlineOutlined'
import ErrorOutlineOutlinedIcon from '@mui/icons-material/ErrorOutlineOutlined'
import LockOutlinedIcon from '@mui/icons-material/LockOutlined'
import PlayArrowOutlinedIcon from '@mui/icons-material/PlayArrowOutlined'
import RefreshOutlinedIcon from '@mui/icons-material/RefreshOutlined'
import ShareOutlinedIcon from '@mui/icons-material/ShareOutlined'
import {
  cancelStudioActionRequest,
  confirmStudioActionRequest,
  fetchStudioActionRequest,
  type StudioActionRequest,
  type StudioActionRequestResponse,
} from '../../../api/studioAgentWorkspace'
import { toErrorMessage } from '../../../lib/queryError'
import {
  actionKindLabel,
  actionStatusLabel,
  confirmationKeyFor,
  requestPreview,
} from './studioAgentActionRequests'
import { StudioAgentActionRequestDetails } from './StudioAgentActionRequestDetails'
import { StudioAgentConfirmationDialog } from './StudioAgentConfirmationDialog'
import { StudioAgentRunItemsPreview } from './StudioAgentRunItemsPreview'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
import styles from './StudioAgentActionRequest.module.css'

function failureMessage(error: unknown): string {
  const status = (error as { status?: unknown })?.status
  if (status === 403)
    return '确认被拒绝：当前 effective_role 不足以执行；未沿用请求时权限。'
  if (status === 404) return '目标已撤权或不存在（404）；未执行任何业务写入。'
  if (status === 409)
    return '请求版本、hash 或业务状态已变化；请重新读取后再确认。'
  return toErrorMessage(error)
}

export function StudioAgentActionRequestCard({
  initialRequest,
  homeWorkspaceId,
}: {
  initialRequest: StudioActionRequest
  homeWorkspaceId: string
}) {
  const queryClient = useQueryClient()
  const access = useStudioWorkspaceAccess()
  const queryKey = ['studio-action-request', homeWorkspaceId, initialRequest.id]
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
  const [dialogOpen, setDialogOpen] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [idempotentReplay, setIdempotentReplay] = useState(false)
  const [previewValid, setPreviewValid] = useState(
    request.action.kind !== 'run_expansion_resume'
  )
  const inFlight = useRef(false)
  const confirmTriggerRef = useRef<HTMLButtonElement>(null)
  const preview = requestPreview(request)
  const hasAuthoritativeSnapshot =
    query.isSuccess && query.isFetchedAfterMount && !query.isError
  const canRequest =
    access.canRequest(request.target_workspace_id) &&
    hasAuthoritativeSnapshot &&
    !query.isError
  const busy = confirming || cancelling
  const canConfirm =
    request.status === 'pending' ||
    request.status === 'confirming' ||
    request.status === 'confirmed'
  const onPreviewValidation = useCallback((valid: boolean) => {
    setPreviewValid(valid)
  }, [])

  function restoreTriggerFocus() {
    confirmTriggerRef.current?.focus()
  }

  function closeDialog() {
    if (inFlight.current) return
    setDialogOpen(false)
    access.setActiveConfirmationId(null)
  }

  function openDialog() {
    if (
      !canConfirm ||
      !canRequest ||
      busy ||
      access.activeConfirmationId !== null ||
      (request.action.kind === 'run_expansion_resume' && !previewValid)
    ) {
      return
    }
    setError(null)
    access.setActiveConfirmationId(request.id)
    setDialogOpen(true)
  }

  async function confirm() {
    if (inFlight.current || !dialogOpen || !hasAuthoritativeSnapshot) return
    inFlight.current = true
    setConfirming(true)
    setError(null)
    const replay = request.status === 'confirmed'
    try {
      const response = await confirmStudioActionRequest(
        request,
        confirmationKeyFor(request.id)
      )
      queryClient.setQueryData(queryKey, response)
      setIdempotentReplay(replay)
      setDialogOpen(false)
      access.setActiveConfirmationId(null)
    } catch (cause) {
      setError(failureMessage(cause))
      setDialogOpen(false)
      access.setActiveConfirmationId(null)
      await query.refetch()
    } finally {
      inFlight.current = false
      setConfirming(false)
    }
  }

  async function cancel() {
    if (inFlight.current || request.status !== 'pending' || !canRequest) return
    inFlight.current = true
    setCancelling(true)
    setError(null)
    try {
      const response = await cancelStudioActionRequest(request)
      queryClient.setQueryData(queryKey, response)
    } catch (cause) {
      setError(failureMessage(cause))
      await query.refetch()
    } finally {
      inFlight.current = false
      setCancelling(false)
    }
  }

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
            <span className={styles.kind}>{request.action.kind}</span>
            <span className={`${styles.statusBadge} ${styles[tone]}`}>
              {actionStatusLabel(request)}
            </span>
          </div>
          <p className={styles.subtitle}>
            {request.status === 'pending' &&
              '请求已创建，尚未执行业务写入。只有完整登录会话确认后才继续。'}
            {request.status === 'confirming' &&
              '确认在途；重复操作沿用同一确认幂等键，租约过期后可恢复。'}
            {request.status === 'confirmed' &&
              (request.action.kind === 'run_create'
                ? `第一次确认已完成，当前状态 ${request.result?.batch_status ?? 'confirmed'}；此步不会直接展开目标 jobs。`
                : '完整会话确认已完成；重复确认只返回同一结果。')}
            {request.status === 'cancelled' && '请求已取消，未执行业务写入。'}
            {request.status === 'expired' &&
              '请求已过期，请让 Agent 重新创建。'}
          </p>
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
          正在核对 full-session request 快照；首次读取成功前不能确认或取消。
        </div>
      )}
      {!canRequest && !terminal && (
        <div className={styles.inlineWarning} role="note">
          目标当前角色为{' '}
          {access.roleFor(request.target_workspace_id) ?? '不可访问'}。 viewer /
          non-member 不能确认或取消；服务端会重新鉴权。
        </div>
      )}
      {shownError && (
        <div className={styles.inlineError} role="alert">
          <ErrorOutlineOutlinedIcon fontSize="small" />
          <span>{shownError}</span>
        </div>
      )}
      {idempotentReplay && (
        <div className={styles.inlineInfo} role="status">
          重复确认已幂等返回原 request；没有创建第二条分享、run 或 items。
        </div>
      )}
      <div className={styles.actions}>
        <span className={styles.actionNote}>
          {terminal
            ? '终态请求不能直接重复；请重新发起。'
            : 'hash、版本、当前权限与 items_total 均由服务端复核。'}
        </span>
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
            {cancelling ? '取消中…' : '取消请求'}
          </button>
        )}
        {canConfirm && (
          <button
            ref={confirmTriggerRef}
            type="button"
            className={styles.primaryButton}
            disabled={
              !canRequest ||
              busy ||
              access.activeConfirmationId !== null ||
              (request.action.kind === 'run_expansion_resume' && !previewValid)
            }
            onClick={openDialog}
          >
            <LockOutlinedIcon fontSize="inherit" />
            {request.status === 'confirmed'
              ? '重复确认（幂等）'
              : request.status === 'confirming'
                ? '恢复确认'
                : request.action.kind === 'run_expansion_resume'
                  ? '确认并继续运行'
                  : '完整会话确认'}
          </button>
        )}
      </div>
      <StudioAgentConfirmationDialog
        request={request}
        homeWorkspaceId={homeWorkspaceId}
        open={dialogOpen}
        busy={confirming}
        onClose={closeDialog}
        onConfirm={() => void confirm()}
        onRestoreFocus={restoreTriggerFocus}
      />
    </article>
  )
}
