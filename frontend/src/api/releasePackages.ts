import type { components } from '../generated/api'
import { api } from './core'
import { BULK_REQUEST_TIMEOUT } from './requestTimeout'

type ApiSchemas = components['schemas']

export type ReleasePackage = ApiSchemas['ReleasePackageRecord']
export type ReleasePackageJob = ApiSchemas['ReleasePackageJobResponse']
export type ReleasePackageItem = ApiSchemas['ReleasePackageItemRecord']
export type ReleasePackageRetryResponse =
  | ApiSchemas['WorkspacePackageResponse']
  | ApiSchemas['JobBatchOperationAcceptedResponse']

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
): Promise<ApiSchemas['ReleasePackageJobsResponse']> {
  const query = new URLSearchParams({ limit: '1000' })
  if (cursor) query.set('cursor', cursor)
  return api<ApiSchemas['ReleasePackageJobsResponse']>(
    `${endpoint(workspaceId, packageId)}/jobs?${query}`,
    { signal }
  )
}

export function fetchReleasePackageItemsPage(
  workspaceId: string,
  packageId: number,
  cursor: string | null,
  signal?: AbortSignal
): Promise<ApiSchemas['ReleasePackageItemsResponse']> {
  const query = new URLSearchParams({ limit: '1000' })
  if (cursor) query.set('cursor', cursor)
  return api<ApiSchemas['ReleasePackageItemsResponse']>(
    `${endpoint(workspaceId, packageId)}/items?${query}`,
    { signal }
  )
}

async function collectPages<Page extends { next_cursor?: string | null }, Item>(
  load: (cursor: string | null) => Promise<Page>,
  items: (page: Page) => Item[]
): Promise<Item[]> {
  const collected: Item[] = []
  let cursor: string | null = null
  do {
    const page = await load(cursor)
    collected.push(...items(page))
    cursor = page.next_cursor ?? null
  } while (cursor)
  return collected
}

export function fetchAllReleasePackageJobs(
  workspaceId: string,
  packageId: number,
  signal?: AbortSignal
): Promise<ReleasePackageJob[]> {
  return collectPages(
    (cursor) =>
      fetchReleasePackageJobsPage(workspaceId, packageId, cursor, signal),
    (page) => page.jobs
  )
}

export function fetchAllReleasePackageItems(
  workspaceId: string,
  packageId: number,
  signal?: AbortSignal
): Promise<ReleasePackageItem[]> {
  return collectPages(
    (cursor) =>
      fetchReleasePackageItemsPage(workspaceId, packageId, cursor, signal),
    (page) => page.items
  )
}

export function retryReleasePackage(
  workspaceId: string,
  packageId: number,
  idempotencyKey: string
): Promise<ReleasePackageRetryResponse> {
  const body: components['schemas']['WorkspacePackageRetryRequest'] = {
    idempotency_key: idempotencyKey,
  }
  return api<ReleasePackageRetryResponse>(
    `${endpoint(workspaceId, packageId)}/retry`,
    {
      method: 'POST',
      body: JSON.stringify(body),
      timeoutMs: BULK_REQUEST_TIMEOUT,
    }
  )
}

export function releasePackageDownloadUrl(
  workspaceId: string,
  packageId: number
): string {
  return `${endpoint(workspaceId, packageId)}/download`
}
