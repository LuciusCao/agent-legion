import { useCallback, useEffect } from 'react'
import {
  useQuery,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query'
import {
  batchAddJobLabel,
  createJobLabel,
  deleteJobLabel,
  fetchJobLabels,
  removeJobLabelAssociation,
  updateJobLabel,
  type BatchAddJobLabelRequest,
  type JobLabelCatalogResponse,
  type JobLabelCreateRequest,
  type JobLabelDetail,
  type JobLabelPatchRequest,
  type JobLabelRecord,
} from '../api/jobLabels'
import { fetchJobFacets } from '../api/jobFacets'
import { loadWorkspaceJobsSnapshot } from './loadWorkspaceJobsSnapshot'
import { queryKeys } from '../lib/queryKeys'
import { useJobStore } from '../stores/jobStore'
import { toJobListFilterParams } from '../stores/job/listFilterParams'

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

async function withPermissionRefresh<T>(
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

async function refreshFacets(workspaceId: string): Promise<void> {
  const state = useJobStore.getState()
  if (state.jobsWorkspaceId !== workspaceId) return
  try {
    const facets = await fetchJobFacets(
      workspaceId,
      toJobListFilterParams(state.filterConfig)
    )
    useJobStore.getState().setFacets(workspaceId, facets)
  } catch {
    return
  }
}

async function refreshCatalog(
  queryClient: QueryClient,
  workspaceId: string
): Promise<readonly JobLabelRecord[]> {
  await queryClient.invalidateQueries({
    queryKey: queryKeys.jobLabels(workspaceId),
  })
  const catalog = queryClient.getQueryData<JobLabelCatalogResponse>(
    queryKeys.jobLabels(workspaceId)
  )
  const labels = catalog?.labels ?? []
  reconcileJobLabelFilter(workspaceId, labels)
  return labels
}

export function useJobLabels(workspaceId: string | undefined, enabled = true) {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: queryKeys.jobLabels(workspaceId ?? ''),
    queryFn: ({ signal }) => fetchJobLabels(workspaceId!, signal),
    enabled: enabled && Boolean(workspaceId),
  })
  useEffect(() => {
    if (!workspaceId || !query.data) return
    reconcileJobLabelFilter(workspaceId, query.data.labels)
  }, [query.data, workspaceId])

  const addToJobs = useCallback(
    async (request: BatchAddJobLabelRequest) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        batchAddJobLabel(workspaceId, request)
      )
      await refreshCatalog(queryClient, workspaceId)
      await loadWorkspaceJobsSnapshot(queryClient, workspaceId, () => false)
      return response
    },
    [queryClient, workspaceId]
  )

  const createLabel = useCallback(
    async (request: JobLabelCreateRequest) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        createJobLabel(workspaceId, request)
      )
      await refreshCatalog(queryClient, workspaceId)
      await refreshFacets(workspaceId)
      return response
    },
    [queryClient, workspaceId]
  )

  const updateLabel = useCallback(
    async (labelId: string, request: JobLabelPatchRequest) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        updateJobLabel(workspaceId, labelId, request)
      )
      await refreshCatalog(queryClient, workspaceId)
      await loadWorkspaceJobsSnapshot(queryClient, workspaceId, () => false)
      return response
    },
    [queryClient, workspaceId]
  )

  const deleteLabel = useCallback(
    async (label: JobLabelRecord) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        deleteJobLabel(workspaceId, label.id)
      )
      await refreshCatalog(queryClient, workspaceId)
      await loadWorkspaceJobsSnapshot(queryClient, workspaceId, () => false)
      return response
    },
    [queryClient, workspaceId]
  )

  const removeAssociation = useCallback(
    async (jobId: string, label: JobLabelDetail) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        removeJobLabelAssociation(workspaceId, jobId, label.id)
      )
      await refreshCatalog(queryClient, workspaceId)
      await loadWorkspaceJobsSnapshot(queryClient, workspaceId, () => false)
      return response
    },
    [queryClient, workspaceId]
  )

  return {
    data: query.data,
    addToJobs,
    createLabel,
    updateLabel,
    deleteLabel,
    removeAssociation,
  }
}
