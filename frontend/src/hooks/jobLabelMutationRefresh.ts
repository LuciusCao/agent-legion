import { createElement } from 'react'
import { Alert, Button } from '@mui/material'
import type { QueryClient } from '@tanstack/react-query'
import type { SxProps, Theme } from '@mui/material/styles'
import type { JobLabelCatalogResponse, JobLabelRecord } from '../api/jobLabels'
import { queryKeys } from '../lib/queryKeys'
import { toErrorMessage } from '../lib/queryError'
import { useJobStore } from '../stores/jobStore'
import { useUiStore } from '../stores/uiStore'
import { loadWorkspaceJobsSnapshot } from './loadWorkspaceJobsSnapshot'
import { refreshJobFacets } from './workspaceFacetsRefresh'

export type JobLabelRefreshErrorHandler = (error: unknown) => void

export function reconcileJobLabelFilter(
  workspaceId: string,
  labels: readonly JobLabelRecord[]
): void {
  const state = useJobStore.getState()
  if (state.jobsWorkspaceId !== workspaceId) return
  const { labelId, label } = state.filterConfig
  if (!labelId) return
  const current = labels.find((candidate) => candidate.id === labelId)
  if (!current) {
    state.setFilterConfig({ labelId: null, label: null })
  } else if (current.name !== label) {
    state.setFilterConfig({ label: current.name })
  }
}

function notifyRefreshError(error: unknown): void {
  useUiStore
    .getState()
    .showToast(
      `标签已保存，但列表刷新失败，请重试刷新：${toErrorMessage(error)}`,
      'error'
    )
}

export async function withPermissionRefresh<T>(
  queryClient: QueryClient,
  mutation: () => Promise<T>
): Promise<T> {
  try {
    return await mutation()
  } catch (error) {
    if (
      typeof error === 'object' &&
      error !== null &&
      'status' in error &&
      (error as { status?: unknown }).status === 403
    ) {
      await queryClient
        .invalidateQueries({ queryKey: queryKeys.workspaces() })
        .catch(() => {})
    }
    throw error
  }
}

export function JobLabelRefreshAlert({
  error,
  onRetry,
  sx,
}: {
  error: string
  onRetry: () => Promise<boolean>
  sx?: SxProps<Theme>
}) {
  if (!error) return null
  return createElement(
    Alert,
    {
      severity: 'warning',
      sx,
      action: createElement(
        Button,
        { size: 'small', onClick: () => void onRetry() },
        '重试刷新'
      ),
    },
    error
  )
}

async function refreshCatalog(
  queryClient: QueryClient,
  workspaceId: string
): Promise<void> {
  await queryClient.invalidateQueries({
    queryKey: queryKeys.jobLabels(workspaceId),
  })
  const refreshError = queryClient.getQueryState(
    queryKeys.jobLabels(workspaceId)
  )?.error
  if (refreshError) throw refreshError
  const catalog = queryClient.getQueryData<JobLabelCatalogResponse>(
    queryKeys.jobLabels(workspaceId)
  )
  reconcileJobLabelFilter(workspaceId, catalog?.labels ?? [])
}

async function attemptRefresh(
  refresh: () => Promise<void>,
  onError?: JobLabelRefreshErrorHandler
): Promise<boolean> {
  try {
    await refresh()
    return true
  } catch (error) {
    ;(onError ?? notifyRefreshError)(error)
    return false
  }
}

export function refreshJobLabelAfterMutation(
  queryClient: QueryClient,
  workspaceId: string,
  includeJobs: boolean,
  onError?: JobLabelRefreshErrorHandler
): Promise<boolean> {
  return attemptRefresh(async () => {
    await refreshCatalog(queryClient, workspaceId)
    if (includeJobs) {
      const refreshed = await loadWorkspaceJobsSnapshot(
        queryClient,
        workspaceId,
        () => false
      )
      if (!refreshed) throw new Error('Facets refresh failed')
    } else {
      const refreshed = await refreshJobFacets(workspaceId, false, () => false)
      if (!refreshed) throw new Error('Facets refresh failed')
    }
  }, onError)
}

export function retryJobLabelRefresh(
  queryClient: QueryClient,
  workspaceId: string,
  onError?: JobLabelRefreshErrorHandler
): Promise<boolean> {
  return attemptRefresh(async () => {
    await refreshCatalog(queryClient, workspaceId)
    const snapshotOk = await loadWorkspaceJobsSnapshot(
      queryClient,
      workspaceId,
      () => false
    )
    const facetsOk = await refreshJobFacets(workspaceId, false, () => false)
    if (!snapshotOk || !facetsOk) throw new Error('Facets refresh failed')
  }, onError)
}
