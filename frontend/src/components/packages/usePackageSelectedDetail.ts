import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import {
  fetchReleasePackage,
  type ReleasePackage,
} from '../../api/releasePackages'
import type { PackageHistoryEntry } from './PackageHistoryList'
import {
  releasePackageActionId,
  type PackageOpenOrigin,
  type ReleasePackageLifecycleAction,
  type ReleasePackagePendingAction,
  type ReleasePackageRetryableAction,
  type ReleasePackageRetryablePendingAction,
} from './releasePackageLifecycle'
import { isReleasePackageTerminal } from './releasePackageState'

type DetailPatch = Partial<Pick<ReleasePackage, 'locked' | 'name'>>

export async function resolveImmutablePackage(
  resolve: (id: number) => Promise<ReleasePackage>,
  id: number
) {
  const pkg = await resolve(id)
  if (pkg.id !== id || pkg.kind !== 'immutable') {
    throw new Error(`发布包 #${id} 当前不可用，请刷新后核实。`)
  }
  return pkg
}

export function patchPackageLock(
  pkg: ReleasePackage | null,
  id: number,
  locked: boolean
) {
  return pkg?.id === id ? { ...pkg, locked: locked ? 1 : 0 } : pkg
}

export function canRequestPackageDelete(
  pkg: ReleasePackage,
  canEdit: boolean,
  pending: ReleasePackagePendingAction | null
) {
  return canEdit && pending === null && pkg.kind === 'immutable' && !pkg.locked
}

export async function runResolvedPackageAction(
  action: ReleasePackageRetryablePendingAction,
  resolve: (id: number) => Promise<ReleasePackage>,
  runAction: (
    action: ReleasePackageRetryableAction,
    pkg: ReleasePackage
  ) => Promise<void>,
  onError: (
    action: ReleasePackageRetryablePendingAction,
    error: unknown
  ) => void
) {
  try {
    const pkg = await resolveImmutablePackage(resolve, action.packageId)
    await runAction(action.action, pkg)
  } catch (error) {
    onError(action, error)
  }
}

export function focusPackageAction(
  {
    action,
    packageId,
    origin,
  }: {
    action: ReleasePackageLifecycleAction | 'open'
    packageId: number
    origin?: PackageOpenOrigin
  },
  selectedId: number | null
) {
  const actualOrigin = origin ?? (selectedId === packageId ? 'detail' : 'list')
  const target = document.getElementById(
    releasePackageActionId(actualOrigin, action, packageId)
  )
  if (target) target.focus()
  else document.getElementById('package-history-title')?.focus()
}

export function usePackageSelectedDetail({
  open,
  workspaceId,
  selectedId,
  entries,
}: {
  open: boolean
  workspaceId: string
  selectedId: number | null
  entries: PackageHistoryEntry[]
}) {
  const [selectedDetail, setSelectedDetail] = useState<ReleasePackage | null>(
    null
  )
  const [refreshError, setRefreshError] = useState<unknown>(null)
  const mutationGeneration = useRef(0)
  const latestPollRequest = useRef(0)
  const openOriginRef = useRef<PackageOpenOrigin>('list')
  const openRef = useRef(open)
  const selectedIdRef = useRef(selectedId)
  const selectedDetailRef = useRef(selectedDetail)
  useLayoutEffect(() => {
    openRef.current = open
    selectedIdRef.current = selectedId
    selectedDetailRef.current = selectedDetail
  }, [open, selectedDetail, selectedId])

  const visibleDetail =
    selectedDetail?.id === selectedId ? selectedDetail : null
  const selectedEntry = entries.find(
    ({ detail }) => detail?.id === selectedId && detail.kind === 'immutable'
  )

  const recordOpenOrigin = useCallback((origin: PackageOpenOrigin) => {
    openOriginRef.current = origin
  }, [])
  const setExactDetail = useCallback((detail: ReleasePackage | null) => {
    mutationGeneration.current += 1
    selectedDetailRef.current = detail
    setSelectedDetail(detail)
    setRefreshError(null)
  }, [])

  const updateSelectedDetail = useCallback((id: number, patch: DetailPatch) => {
    const current = selectedDetailRef.current
    if (current?.id !== id || selectedIdRef.current !== id) return
    const updated = { ...current, ...patch }
    mutationGeneration.current += 1
    selectedDetailRef.current = updated
    setSelectedDetail(updated)
    setRefreshError(null)
  }, [])

  const resolvePackage = useCallback(
    async (id: number): Promise<ReleasePackage> => {
      const exact = selectedDetailRef.current
      if (exact?.id === id && selectedIdRef.current === id) return exact
      const loaded = entries.find((entry) => entry.detail?.id === id)?.detail
      if (loaded) return loaded
      return fetchReleasePackage(workspaceId, id)
    },
    [entries, workspaceId]
  )

  useEffect(() => {
    if (!open || !visibleDetail || isReleasePackageTerminal(visibleDetail)) {
      return
    }
    const id = visibleDetail.id
    const timer = window.setInterval(async () => {
      const request = ++latestPollRequest.current
      const generation = mutationGeneration.current
      try {
        const detail = await fetchReleasePackage(workspaceId, id)
        if (
          request !== latestPollRequest.current ||
          generation !== mutationGeneration.current ||
          !openRef.current ||
          selectedIdRef.current !== id
        ) {
          return
        }
        selectedDetailRef.current = detail
        setSelectedDetail(detail)
        setRefreshError(null)
      } catch (error) {
        if (
          request === latestPollRequest.current &&
          generation === mutationGeneration.current &&
          openRef.current &&
          selectedIdRef.current === id
        ) {
          setRefreshError(error)
        }
      }
    }, 2000)
    return () => window.clearInterval(timer)
  }, [open, visibleDetail, workspaceId])

  return {
    selectedPackage: visibleDetail ?? selectedEntry?.detail ?? null,
    selectedEntryError: visibleDetail ? null : selectedEntry?.error,
    shareEntries: visibleDetail
      ? [
          { summary: visibleDetail, detail: visibleDetail, error: null },
          ...entries.filter((entry) => entry.summary.id !== visibleDetail.id),
        ]
      : entries,
    navigation: { refreshError, setExactDetail, recordOpenOrigin },
    lifecycle: { openOriginRef, resolvePackage },
    updateSelectedDetail,
    resolvePackage,
  }
}
