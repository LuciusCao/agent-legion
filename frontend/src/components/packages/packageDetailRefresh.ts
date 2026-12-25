import {
  fetchReleasePackage,
  type ReleasePackage,
} from '../../api/releasePackages'
import type { PackageHistoryEntry } from './PackageHistoryList'
import { isReleasePackageTerminal } from './releasePackageState'

export type PackageRefreshError = { id: number; error: unknown }
type Ref<T> = { current: T }

type RefreshOptions = {
  openRef: Ref<boolean>
  selectedDetailRef: Ref<ReleasePackage | null>
  selectedIdRef: Ref<number | null>
  latestPollRequest: Ref<number>
  mutationGeneration: Ref<number>
  workspaceId: string
  reload: () => Promise<unknown>
  setExactDetail: (detail: ReleasePackage | null) => void
  setSelectedDetail: (detail: ReleasePackage) => void
  setRefreshError: (error: PackageRefreshError | null) => void
  onMissing: (id: number) => void
}

function isCurrent(
  {
    openRef,
    selectedIdRef,
    latestPollRequest,
    mutationGeneration,
  }: RefreshOptions,
  id: number,
  request: number,
  generation: number
) {
  return (
    request === latestPollRequest.current &&
    generation === mutationGeneration.current &&
    openRef.current &&
    selectedIdRef.current === id
  )
}

export function makePackageShareEntries(
  visibleDetail: ReleasePackage | null,
  entries: PackageHistoryEntry[]
) {
  if (!visibleDetail) return entries
  return [
    { summary: visibleDetail, detail: visibleDetail, error: null },
    ...entries.filter((entry) => entry.summary.id !== visibleDetail.id),
  ]
}

export async function resolvePackageSnapshot(
  selectedDetailRef: Ref<ReleasePackage | null>,
  selectedIdRef: Ref<number | null>,
  entries: PackageHistoryEntry[],
  workspaceId: string,
  id: number
) {
  const exact = selectedDetailRef.current
  if (exact?.id === id && selectedIdRef.current === id) return exact
  const loaded = entries.find((entry) => entry.detail?.id === id)?.detail
  if (loaded) return loaded
  return fetchReleasePackage(workspaceId, id)
}

export function createSelectedDetailUpdater({
  selectedDetailRef,
  selectedIdRef,
  mutationGeneration,
  setSelectedDetail,
  setRefreshError,
}: {
  selectedDetailRef: Ref<ReleasePackage | null>
  selectedIdRef: Ref<number | null>
  mutationGeneration: Ref<number>
  setSelectedDetail: (detail: ReleasePackage) => void
  setRefreshError: (error: PackageRefreshError | null) => void
}) {
  return (
    id: number,
    patch: Partial<Pick<ReleasePackage, 'locked' | 'name'>>
  ) => {
    const current = selectedDetailRef.current
    if (current?.id !== id || selectedIdRef.current !== id) return
    const updated = { ...current, ...patch }
    mutationGeneration.current += 1
    selectedDetailRef.current = updated
    setSelectedDetail(updated)
    setRefreshError(null)
  }
}

export function findSelectedPackageEntry(
  entries: PackageHistoryEntry[],
  selectedId: number | null
) {
  return entries.find(
    ({ detail }) => detail?.id === selectedId && detail.kind === 'immutable'
  )
}

export function createPackageDetailRefresher(options: RefreshOptions) {
  const handleRefreshError = (
    id: number,
    error: unknown,
    request: number,
    generation: number
  ) => {
    if (!isCurrent(options, id, request, generation)) return
    options.setRefreshError({ id, error })
    if ((error as { status?: unknown }).status === 404) options.onMissing(id)
  }

  const refreshSelectedPackage = async () => {
    const id = options.selectedIdRef.current
    if (id === null) {
      await options.reload()
      return
    }
    const request = ++options.latestPollRequest.current
    const generation = options.mutationGeneration.current
    try {
      const [detail] = await Promise.all([
        fetchReleasePackage(options.workspaceId, id),
        options.reload(),
      ])
      if (!isCurrent(options, id, request, generation)) return
      options.setExactDetail(detail)
    } catch (error) {
      handleRefreshError(id, error, request, generation)
    }
  }

  return {
    refreshSelectedPackage,
    handleRefreshError,
    updateSelectedDetail: createSelectedDetailUpdater(options),
  }
}

export function hasPendingReleasePackage(entries: PackageHistoryEntry[]) {
  return entries.some(
    (entry) =>
      entry.detail?.kind === 'immutable' &&
      !isReleasePackageTerminal(entry.detail)
  )
}
