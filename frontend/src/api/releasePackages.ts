import type { components } from '../generated/api'
import { api } from './core'

type ApiSchemas = components['schemas']

export type ReleasePackage = ApiSchemas['ReleasePackageRecord']
export type ReleasePackageJob = ApiSchemas['ReleasePackageJobResponse']
export type ReleasePackageItem = ApiSchemas['ReleasePackageItemRecord']
export type ReleasePackageJobsResponse =
  ApiSchemas['ReleasePackageJobsResponse']
export type ReleasePackageItemsResponse =
  ApiSchemas['ReleasePackageItemsResponse']

const endpoint = (workspaceId: string, packageId: number) =>
  `/api/workspaces/${encodeURIComponent(workspaceId)}/packages/${packageId}`

export function fetchReleasePackage(
  workspaceId: string,
  packageId: number,
  signal?: AbortSignal
): Promise<ReleasePackage> {
  return api<ReleasePackage>(endpoint(workspaceId, packageId), { signal })
}

export function fetchReleasePackageJobsPage(
  workspaceId: string,
  packageId: number,
  cursor: string | null,
  signal?: AbortSignal
): Promise<ReleasePackageJobsResponse> {
  const query = new URLSearchParams({ limit: '1000' })
  if (cursor) query.set('cursor', cursor)
  return api<ReleasePackageJobsResponse>(
    `${endpoint(workspaceId, packageId)}/jobs?${query}`,
    { signal }
  )
}

export function fetchReleasePackageItemsPage(
  workspaceId: string,
  packageId: number,
  cursor: string | null,
  signal?: AbortSignal
): Promise<ReleasePackageItemsResponse> {
  const query = new URLSearchParams({ limit: '1000' })
  if (cursor) query.set('cursor', cursor)
  return api<ReleasePackageItemsResponse>(
    `${endpoint(workspaceId, packageId)}/items?${query}`,
    { signal }
  )
}

export async function fetchAllReleasePackageJobs(
  workspaceId: string,
  packageId: number,
  signal?: AbortSignal
): Promise<ReleasePackageJob[]> {
  const jobs: ReleasePackageJob[] = []
  let cursor: string | null = null
  do {
    const page = await fetchReleasePackageJobsPage(
      workspaceId,
      packageId,
      cursor,
      signal
    )
    jobs.push(...page.jobs)
    cursor = page.next_cursor ?? null
  } while (cursor)
  return jobs
}

export async function fetchAllReleasePackageItems(
  workspaceId: string,
  packageId: number,
  signal?: AbortSignal
): Promise<ReleasePackageItem[]> {
  const items: ReleasePackageItem[] = []
  let cursor: string | null = null
  do {
    const page = await fetchReleasePackageItemsPage(
      workspaceId,
      packageId,
      cursor,
      signal
    )
    items.push(...page.items)
    cursor = page.next_cursor ?? null
  } while (cursor)
  return items
}

export function releasePackageDownloadUrl(
  workspaceId: string,
  packageId: number
): string {
  return `${endpoint(workspaceId, packageId)}/download`
}
