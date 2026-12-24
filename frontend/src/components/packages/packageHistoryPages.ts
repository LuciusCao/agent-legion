import { fetchWorkspacePackages } from '../../api'
import { fetchReleasePackage } from '../../api/releasePackages'
import type { WorkspacePackagesQuery } from '../../types/packageTypes'
import type { PackageHistoryEntry } from './PackageHistoryList'

export type PackageHistoryPage = {
  nextCursor: string | null
  entries: PackageHistoryEntry[]
}

export async function fetchPackageHistoryPage(
  workspaceId: string,
  options: WorkspacePackagesQuery | undefined,
  previousEntries: { readonly current: PackageHistoryEntry[] }
): Promise<PackageHistoryPage> {
  const data = options
    ? await fetchWorkspacePackages(workspaceId, options)
    : await fetchWorkspacePackages(workspaceId)
  const details = await Promise.allSettled(
    data.packages.map((pkg) => fetchReleasePackage(workspaceId, pkg.id))
  )
  const previousById = new Map(
    previousEntries.current.map((entry) => [entry.summary.id, entry.detail])
  )
  return {
    nextCursor: data.next_cursor ?? null,
    entries: data.packages.map((summary, index) => {
      const detail = details[index]
      return {
        summary,
        detail:
          detail.status === 'fulfilled'
            ? detail.value
            : (previousById.get(summary.id) ?? null),
        error: detail.status === 'rejected' ? detail.reason : null,
      }
    }),
  }
}

export function mergePackageHistoryPages(pages: PackageHistoryPage[]) {
  const ids = new Set<number>()
  const entries = pages
    .flatMap((page) => page.entries)
    .filter((entry) => {
      if (ids.has(entry.summary.id)) return false
      ids.add(entry.summary.id)
      return true
    })
  const cursors: Array<string | null> = [null]
  for (let index = 0; index < pages.length - 1; index += 1) {
    cursors.push(pages[index].nextCursor)
  }
  return { entries, cursors }
}
