import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from 'react'
import { deleteWorkspacePackage, updateWorkspacePackage } from '../../api'
import {
  releasePackageDownloadUrl,
  retryReleasePackage,
  type ReleasePackage,
} from '../../api/releasePackages'
import { isJobBatchAccepted } from '../../api/jobBatchOperationsApi'
import { newSubmissionKey } from '../../features/sharedResources/sharedResourceSource'
import { triggerDownload } from '../../lib/download'
import { toErrorMessage } from '../../lib/queryError'
import { notifyJobBatchAccepted } from '../../stores/taskCenterStore'
import type { PackageHistoryEntry } from './PackageHistoryList'
import {
  canDownloadReleasePackage,
  isLockedDeleteError,
  releasePackageActionId,
  releasePackageActionLabels,
  type ReleasePackageLifecycleAction,
  type ReleasePackageNotice,
  type ReleasePackagePendingAction,
  type ReleasePackageRetryableAction,
  type ReleasePackageRetryablePendingAction,
} from './releasePackageLifecycle'

type FocusRequest = {
  token: number
  kind: 'busy' | 'feedback' | 'retry-error' | 'detail' | 'history' | 'action'
  action?: {
    action: ReleasePackageLifecycleAction | 'open'
    packageId: number
  }
}

function focusElement(id: string) {
  document.getElementById(id)?.focus()
}

export function useReleasePackageLifecycle({
  workspaceId,
  canEdit,
  entries,
  setEntries,
  selectedId,
  setSelectedId,
  reload,
}: {
  workspaceId: string
  canEdit: boolean
  entries: PackageHistoryEntry[]
  setEntries: Dispatch<SetStateAction<PackageHistoryEntry[]>>
  selectedId: number | null
  setSelectedId: (id: number | null) => void
  reload: (
    force?: boolean,
    queryOverride?: string
  ) => Promise<PackageHistoryEntry[] | null>
}) {
  const [pending, setPending] = useState<ReleasePackagePendingAction | null>(
    null
  )
  const [notice, setNotice] = useState<ReleasePackageNotice | null>(null)
  const [deleteTargetId, setDeleteTargetId] = useState<number | null>(null)
  const [deleteError, setDeleteError] = useState('')
  const [focusRequest, setFocusRequest] = useState<FocusRequest | null>(null)
  const pendingRef = useRef<ReleasePackagePendingAction | null>(null)
  const selectedIdRef = useRef(selectedId)
  const entriesRef = useRef(entries)
  const canEditRef = useRef(canEdit)
  const retryKeysRef = useRef(new Map<number, string>())
  const focusTokenRef = useRef(0)
  const deleteOriginIdRef = useRef<number | null>(null)
  useLayoutEffect(() => {
    selectedIdRef.current = selectedId
    entriesRef.current = entries
    canEditRef.current = canEdit
  }, [canEdit, entries, selectedId])

  const requestFocus = useCallback(
    (
      kind: FocusRequest['kind'],
      action: FocusRequest['action'] | null = null
    ) => {
      setFocusRequest({
        token: ++focusTokenRef.current,
        kind,
        ...(action ? { action } : {}),
      })
    },
    []
  )

  const start = useCallback((action: ReleasePackagePendingAction) => {
    pendingRef.current = action
    setPending(action)
    setNotice(null)
  }, [])

  const finish = useCallback(() => {
    pendingRef.current = null
    setPending(null)
  }, [])

  const patchPackage = useCallback(
    (id: number, locked: boolean) => {
      setEntries((current) =>
        current.map((entry) => ({
          ...entry,
          summary:
            entry.summary.id === id
              ? { ...entry.summary, locked: locked ? 1 : 0 }
              : entry.summary,
          detail:
            entry.detail?.id === id
              ? { ...entry.detail, locked: locked ? 1 : 0 }
              : entry.detail,
        }))
      )
    },
    [setEntries]
  )

  const actionError = useCallback(
    (action: ReleasePackageRetryablePendingAction, error: unknown) => {
      const label = releasePackageActionLabels[action.action]
      const subject =
        action.action === 'retry'
          ? `重试发布包 #${action.packageId}`
          : `${label}发布包 #${action.packageId}`
      setNotice({
        severity: 'error',
        message: `${subject} 失败：${toErrorMessage(error)}。原包状态未改变，可直接重试。`,
        retry: action,
      })
      requestFocus('retry-error')
    },
    [requestFocus]
  )

  const runAction = useCallback(
    async (action: ReleasePackageRetryableAction, pkg: ReleasePackage) => {
      if (pendingRef.current || pkg.kind !== 'immutable') return
      if (action !== 'download' && !canEditRef.current) return
      if (action === 'download' && !canDownloadReleasePackage(pkg)) return
      if (action === 'lock' && pkg.locked) return
      if (action === 'unlock' && !pkg.locked) return
      const pendingAction = { action, packageId: pkg.id }
      const previousIds = new Set(
        entriesRef.current.map((entry) => entry.summary.id)
      )
      if (action === 'retry' && !retryKeysRef.current.has(pkg.id)) {
        retryKeysRef.current.set(pkg.id, newSubmissionKey())
      }
      start(pendingAction)
      try {
        if (action === 'lock' || action === 'unlock') {
          const locked = action === 'lock'
          await updateWorkspacePackage(workspaceId, pkg.id, { locked })
          patchPackage(pkg.id, locked)
          setNotice({
            severity: 'success',
            message: locked
              ? `发布包 #${pkg.id} 已锁定。锁定只阻止删除，不影响查看、下载、Share 或重试失败 Jobs。`
              : `发布包 #${pkg.id} 已解锁，现在可以删除；其他操作语义不变。`,
            retry: null,
          })
          requestFocus('action', {
            action: locked ? 'unlock' : 'lock',
            packageId: pkg.id,
          })
        } else if (action === 'download') {
          await triggerDownload(
            pkg.download_url ?? releasePackageDownloadUrl(workspaceId, pkg.id),
            { fallbackToWindow: false }
          )
          setNotice({
            severity: 'success',
            message: `发布包 #${pkg.id} 下载已开始${pkg.locked ? '；已锁定包仍可下载' : ''}。`,
            retry: null,
          })
          requestFocus('action', pendingAction)
        } else {
          const result = await retryReleasePackage(
            workspaceId,
            pkg.id,
            retryKeysRef.current.get(pkg.id)!
          )
          if (isJobBatchAccepted(result)) {
            notifyJobBatchAccepted(workspaceId, result.operation)
          }
          const refreshed = await reload(true, '')
          const reportedId = isJobBatchAccepted(result)
            ? null
            : (result.package_id ?? null)
          const candidates = (refreshed ?? []).filter(
            (entry) =>
              entry.detail?.kind === 'immutable' &&
              (reportedId !== null
                ? entry.detail.id === reportedId
                : entry.detail.retry_of_package_id === pkg.id &&
                  !previousIds.has(entry.detail.id))
          )
          const created = candidates.length === 1 ? candidates[0].detail : null
          if (!created) {
            setNotice({
              severity: 'warning',
              message:
                '重试请求已受理，但刷新后的包历史中尚未显示新包。请刷新核实，不要重复提交；原包未被修改。',
              retry: null,
            })
            requestFocus('feedback')
            return
          }
          retryKeysRef.current.delete(pkg.id)
          setNotice({
            severity: 'success',
            message: `已创建发布包 #${created.id}（重试自 #${pkg.id}）。仅纳入失败 Jobs，并在受理时重新冻结其当前源快照；原包及其锁定状态保持不变。`,
            retry: null,
          })
          if (selectedIdRef.current === pkg.id) {
            selectedIdRef.current = created.id
            setSelectedId(created.id)
            requestFocus('detail')
          } else {
            requestFocus('feedback')
          }
        }
      } catch (error) {
        actionError(pendingAction, error)
      } finally {
        finish()
      }
    },
    [
      actionError,
      finish,
      patchPackage,
      reload,
      requestFocus,
      setSelectedId,
      start,
      workspaceId,
    ]
  )

  const requestDelete = useCallback((pkg: ReleasePackage) => {
    if (
      pendingRef.current ||
      !canEditRef.current ||
      pkg.kind !== 'immutable' ||
      pkg.locked
    ) {
      return
    }
    setDeleteError('')
    deleteOriginIdRef.current = pkg.id
    setDeleteTargetId(pkg.id)
  }, [])

  const confirmDelete = useCallback(async () => {
    const id = deleteTargetId
    const pkg = entriesRef.current.find(
      (entry) => entry.detail?.id === id && entry.detail.kind === 'immutable'
    )?.detail
    if (!pkg || pendingRef.current || !canEditRef.current || pkg.locked) return
    const pendingAction = { action: 'delete' as const, packageId: pkg.id }
    start(pendingAction)
    setDeleteError('')
    try {
      await deleteWorkspacePackage(workspaceId, pkg.id)
      setEntries((current) =>
        current.filter((entry) => entry.summary.id !== pkg.id)
      )
      if (selectedIdRef.current === pkg.id) {
        selectedIdRef.current = null
        setSelectedId(null)
      }
      setNotice({
        severity: 'success',
        message: `发布包 #${pkg.id} 已删除。源 Jobs 与其他 Workspace 已接收的 Share 材料未受影响。`,
        retry: null,
      })
      setDeleteTargetId(null)
      requestFocus('history')
    } catch (error) {
      if (isLockedDeleteError(error)) {
        patchPackage(pkg.id, true)
        setDeleteError(
          '删除失败：Package is locked（400）。另一成员已先锁定此包；后端在删除时重新校验，未删除任何内容。关闭后可解锁再重试。'
        )
      } else {
        setDeleteError(
          `删除失败：${toErrorMessage(error)}。发布包尚未删除，可关闭后重试。`
        )
      }
    } finally {
      finish()
    }
  }, [
    deleteTargetId,
    finish,
    patchPackage,
    requestFocus,
    setEntries,
    setSelectedId,
    start,
    workspaceId,
  ])

  const closeDelete = useCallback(() => {
    if (pendingRef.current) return
    const id = deleteOriginIdRef.current
    const pkg = entriesRef.current.find(
      (entry) => entry.detail?.id === id
    )?.detail
    setDeleteTargetId(null)
    if (id === null) {
      requestFocus('history')
    } else {
      requestFocus('action', {
        action: pkg?.locked ? 'unlock' : 'delete',
        packageId: id,
      })
    }
  }, [requestFocus])

  const openPackage = useCallback(
    (id: number) => {
      if (pendingRef.current) return
      selectedIdRef.current = id
      setSelectedId(id)
      setNotice(null)
      requestFocus('detail')
    },
    [requestFocus, setSelectedId]
  )

  const backToList = useCallback(() => {
    const previousId = selectedIdRef.current
    selectedIdRef.current = null
    setSelectedId(null)
    if (pendingRef.current) {
      focusElement('release-package-action-status')
    } else {
      setNotice(null)
      if (previousId !== null) {
        requestFocus('action', { action: 'open', packageId: previousId })
      }
    }
  }, [requestFocus, setSelectedId])

  useLayoutEffect(() => {
    if (pending && pending.action !== 'delete') {
      focusElement('release-package-action-status')
    }
  }, [pending])

  useLayoutEffect(() => {
    if (!focusRequest) return
    if (focusRequest.kind === 'busy') {
      focusElement('release-package-action-status')
    } else if (focusRequest.kind === 'feedback') {
      focusElement('release-package-action-result')
    } else if (focusRequest.kind === 'retry-error') {
      focusElement('release-package-action-retry')
    } else if (focusRequest.kind === 'detail') {
      focusElement('release-package-detail-heading')
    } else if (focusRequest.kind === 'history') {
      focusElement('package-history-title')
    } else if (focusRequest.action) {
      const { action, packageId } = focusRequest.action
      const origin = selectedIdRef.current === packageId ? 'detail' : 'list'
      focusElement(releasePackageActionId(origin, action, packageId))
    }
  }, [focusRequest])

  const deleteTarget = entries.find(
    (entry) =>
      entry.detail?.id === deleteTargetId && entry.detail.kind === 'immutable'
  )?.detail

  return {
    pending,
    notice,
    deleteTarget: deleteTarget ?? null,
    deleteError,
    runAction,
    requestDelete,
    confirmDelete,
    closeDelete,
    openPackage,
    backToList,
  }
}
