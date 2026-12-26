import { useCallback, useRef, type Dispatch, type SetStateAction } from 'react'
import { updateWorkspacePackage } from '../../api'
import type { ReleasePackage } from '../../api/releasePackages'
import type { PackageHistoryEntry } from './PackageHistoryList'

export function usePackageRename({
  workspaceId,
  setEntries,
  reload,
  onUpdated,
}: {
  workspaceId: string
  setEntries: Dispatch<SetStateAction<PackageHistoryEntry[]>>
  reload: (
    force?: boolean,
    queryOverride?: string
  ) => Promise<PackageHistoryEntry[] | null>
  onUpdated?: (id: number, name: string) => void
}) {
  const requests = useRef(new Map<number, number>())

  return useCallback(
    async (pkg: ReleasePackage, name: string) => {
      const request = (requests.current.get(pkg.id) ?? 0) + 1
      requests.current.set(pkg.id, request)
      const updated = await updateWorkspacePackage(workspaceId, pkg.id, {
        name,
      })
      if (requests.current.get(pkg.id) !== request) return
      const currentName = updated.name ?? ''
      setEntries((current) =>
        current.map((entry) =>
          entry.summary.id === pkg.id
            ? {
                ...entry,
                summary: { ...entry.summary, name: currentName },
                detail: entry.detail
                  ? { ...entry.detail, name: currentName }
                  : null,
              }
            : entry
        )
      )
      await reload(true)
      onUpdated?.(pkg.id, currentName)
    },
    [onUpdated, reload, setEntries, workspaceId]
  )
}
