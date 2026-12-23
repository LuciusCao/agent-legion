import { useEffect, useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
} from '@mui/material'
import { fetchStudioTargetAuthoringSnapshot } from '../../../api/studioAgentAuthoring'
import { actionKindLabel } from './studioAgentActionRequests'
import { actionWorkspaceName } from './StudioAgentActionRequestDetails'
import {
  diffAuthoringText,
  studioAuthoringChangesQueryKey,
  type AuthoringFileChange,
  type StudioAuthoringRequest,
} from './studioAgentAuthoringChanges'
import { failureMessage } from './studioActionConfirmationErrors'
import {
  buildStudioReviewChangeModel,
  isStudioNodeCodePublishRequest,
  type StudioNodeCodePublishRequest,
  type StudioReviewChangeModel,
} from './studioAgentNodeCodePublishChanges'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
import styles from './StudioAgentAuthoringChanges.module.css'

const STATUS_LABELS = {
  added: '新增',
  modified: '修改',
  removed: '删除',
  unchanged: '内容不变',
  unknown: '当前内容不完整',
} as const

function TextDiff({ change }: { change: AuthoringFileChange }) {
  const rows = diffAuthoringText(change.before, change.after)
  return (
    <div className={styles.diff} aria-label={`${change.path}逐行差异`}>
      {rows.map((row, index) => (
        <div
          className={`${styles.diffRow} ${styles[row.type] ?? ''}`}
          key={`${index}:${row.type}`}
        >
          <span className={styles.diffPrefix} aria-hidden="true">
            {row.type === 'added' ? '+' : row.type === 'removed' ? '−' : ' '}
          </span>
          <span className={styles.diffText}>{row.text || ' '}</span>
        </div>
      ))}
    </div>
  )
}

function ChangeView({ change }: { change: AuthoringFileChange }) {
  return (
    <section className={styles.change} aria-label={`${change.path}变更`}>
      <div className={styles.changeHeading}>
        <strong className={styles.changePath}>{change.path}</strong>
        <span className={styles.changeStatus}>
          {STATUS_LABELS[change.status]}
        </span>
      </div>
      {change.status === 'unchanged' && (
        <details className={styles.unchangedContent}>
          <summary>查看内容</summary>
          <pre>{change.after}</pre>
        </details>
      )}
      {change.status === 'unknown' && (
        <>
          <p className={styles.latest}>
            当前文件只读取到部分内容，不能据此判断完整差异；请让 Agent
            重新读取后再建议。
          </p>
          <div className={styles.snapshotPair}>
            <section>
              <h4>当前已读取内容</h4>
              <pre>{change.before}</pre>
            </section>
            <section>
              <h4>Agent 建议</h4>
              <pre>{change.after}</pre>
            </section>
          </div>
        </>
      )}
      {change.status !== 'unchanged' && change.status !== 'unknown' && (
        <TextDiff change={change} />
      )}
    </section>
  )
}

export function StudioAgentAuthoringChangesDialog({
  request,
  homeWorkspaceId,
  sessionId,
  open,
  onClose,
  onRestoreFocus,
  onCurrentnessChange,
  onConfirmationNoteChange,
}: {
  request: StudioAuthoringRequest | StudioNodeCodePublishRequest
  homeWorkspaceId: string
  sessionId: string
  open: boolean
  onClose: () => void
  onRestoreFocus: () => void
  onCurrentnessChange?: (current: boolean) => void
  onConfirmationNoteChange?: (note: string | null) => void
}) {
  const access = useStudioWorkspaceAccess()
  const queryKey = [
    ...studioAuthoringChangesQueryKey(sessionId, request),
    homeWorkspaceId,
  ] as const
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) =>
      fetchStudioTargetAuthoringSnapshot(homeWorkspaceId, request, signal),
    enabled: open,
    refetchOnMount: 'always',
    refetchOnWindowFocus: false,
    retry: false,
  })
  const errorStatus = (query.error as { status?: unknown } | null)?.status
  const refreshAccess = access.refresh
  useEffect(() => {
    if (errorStatus === 403 || errorStatus === 404) void refreshAccess()
  }, [errorStatus, refreshAccess])
  const modelResult = useMemo<{
    model: StudioReviewChangeModel | null
    invalid: boolean
  }>(() => {
    if (!query.data) return { model: null, invalid: false }
    try {
      return {
        model: buildStudioReviewChangeModel(request, query.data),
        invalid: false,
      }
    } catch {
      return { model: null, invalid: true }
    }
  }, [query.data, request])
  const model = modelResult.model
  useEffect(() => {
    if (model) onCurrentnessChange?.(model.current)
    else if (modelResult.invalid) onCurrentnessChange?.(false)
  }, [model, modelResult.invalid, onCurrentnessChange])
  const confirmationNote = query.isError
    ? null
    : (model?.confirmationNote ?? null)
  useEffect(() => {
    onConfirmationNoteChange?.(confirmationNote)
  }, [confirmationNote, query.isError, onConfirmationNoteChange])
  const targetName = actionWorkspaceName(access, request.target_workspace_id)
  const publishing = isStudioNodeCodePublishRequest(request)

  return (
    <Dialog
      open={open}
      onClose={onClose}
      TransitionProps={{ onExited: onRestoreFocus }}
      fullWidth
      maxWidth="md"
      aria-labelledby="authoring-changes-title"
    >
      <DialogTitle id="authoring-changes-title">
        {publishing ? '查看代码差异' : '查看变更'}
      </DialogTitle>
      <DialogContent dividers className={styles.content}>
        <DialogContentText className={styles.summary}>
          {actionKindLabel(request)} · {publishing ? '发布到' : '保存到'}「
          {targetName}」
        </DialogContentText>
        {query.isError && (
          <div className={styles.error} role="alert">
            {failureMessage(query.error)}
          </div>
        )}
        {modelResult.invalid && (
          <div className={styles.error} role="alert">
            读取结果与这份建议不匹配，未展示变更。请重新读取；若仍存在，请让
            Agent 重新提出。
          </div>
        )}
        {!query.isError && !modelResult.invalid && !model && (
          <p className={styles.notice} role="status">
            正在读取目标的最新内容…
          </p>
        )}
        {model && (
          <>
            {!model.current && request.status !== 'confirmed' && (
              <p className={styles.latest} role="alert">
                {publishing
                  ? '节点类型、capability 或原草稿已更新，这份发布建议已失效。不会用另一份当前草稿冒充原建议；请让 Agent 重新提出。'
                  : '目标内容已更新。下面展示最新权威内容与这份原建议的差异；请让 Agent 基于最新内容重新提出，不能直接改写这份建议。'}
              </p>
            )}
            {model.current && query.isFetching && (
              <p className={styles.notice} role="status">
                正在重新核对最新内容；当前先显示上一次成功读取的结果。
              </p>
            )}
            <p className={styles.notice}>{model.impact}</p>
            {model.context.length > 0 && (
              <ul className={styles.context}>
                {model.context.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            )}
            {model.changes.length === 0 && (
              <p className={styles.summary}>
                {model.emptyMessage ?? '当前内容与建议一致，没有文件变化。'}
              </p>
            )}
            {model.changes.map((change) => (
              <ChangeView change={change} key={change.path} />
            ))}
            <DialogContentText className={styles.summary} sx={{ mt: 2, mb: 0 }}>
              {model.currentLabel}
              {query.dataUpdatedAt > 0
                ? ` · 读取于 ${new Date(query.dataUpdatedAt).toLocaleString('zh-CN')}`
                : ''}
            </DialogContentText>
          </>
        )}
      </DialogContent>
      <DialogActions className={styles.actions}>
        <Button
          variant="outlined"
          disabled={query.isFetching}
          onClick={() => void query.refetch()}
        >
          {query.isFetching ? '正在读取…' : '重新读取'}
        </Button>
        <Button variant="contained" onClick={onClose} autoFocus>
          返回建议
        </Button>
      </DialogActions>
    </Dialog>
  )
}
