import { useCallback, useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  batchAddJobLabel,
  createJobLabel,
  deleteJobLabel,
  fetchJobLabels,
  removeJobLabelAssociation,
  updateJobLabel,
  type BatchAddJobLabelRequest,
  type JobLabelCreateRequest,
  type JobLabelDetail,
  type JobLabelPatchRequest,
  type JobLabelRecord,
} from '../api/jobLabels'
import { queryKeys } from '../lib/queryKeys'
import { toErrorMessage } from '../lib/queryError'
import {
  refreshJobLabelAfterMutation,
  retryJobLabelRefresh,
  reconcileJobLabelFilter,
  withPermissionRefresh,
  type JobLabelRefreshErrorHandler,
} from './jobLabelMutationRefresh'

export { reconcileJobLabelFilter } from './jobLabelMutationRefresh'

export function useJobLabels(workspaceId: string | undefined, enabled = true) {
  const queryClient = useQueryClient()
  const [refreshError, setRefreshError] = useState('')
  const handleRefreshError = useCallback((error: unknown) => {
    setRefreshError(
      error ? `标签已保存，但列表刷新失败：${toErrorMessage(error)}` : ''
    )
  }, [])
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
    async (
      request: BatchAddJobLabelRequest,
      onRefreshError?: JobLabelRefreshErrorHandler
    ) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        batchAddJobLabel(workspaceId, request)
      )
      await refreshJobLabelAfterMutation(
        queryClient,
        workspaceId,
        true,
        onRefreshError ?? handleRefreshError
      )
      return response
    },
    [queryClient, workspaceId, handleRefreshError]
  )

  const createLabel = useCallback(
    async (
      request: JobLabelCreateRequest,
      onRefreshError?: JobLabelRefreshErrorHandler
    ) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        createJobLabel(workspaceId, request)
      )
      await refreshJobLabelAfterMutation(
        queryClient,
        workspaceId,
        false,
        onRefreshError ?? handleRefreshError
      )
      return response
    },
    [queryClient, workspaceId, handleRefreshError]
  )

  const updateLabel = useCallback(
    async (
      labelId: string,
      request: JobLabelPatchRequest,
      onRefreshError?: JobLabelRefreshErrorHandler
    ) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        updateJobLabel(workspaceId, labelId, request)
      )
      await refreshJobLabelAfterMutation(
        queryClient,
        workspaceId,
        true,
        onRefreshError ?? handleRefreshError
      )
      return response
    },
    [queryClient, workspaceId, handleRefreshError]
  )

  const deleteLabel = useCallback(
    async (
      label: JobLabelRecord,
      onRefreshError?: JobLabelRefreshErrorHandler
    ) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        deleteJobLabel(workspaceId, label.id)
      )
      await refreshJobLabelAfterMutation(
        queryClient,
        workspaceId,
        true,
        onRefreshError ?? handleRefreshError
      )
      return response
    },
    [queryClient, workspaceId, handleRefreshError]
  )

  const removeAssociation = useCallback(
    async (
      jobId: string,
      label: JobLabelDetail,
      onRefreshError?: JobLabelRefreshErrorHandler
    ) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await withPermissionRefresh(queryClient, () =>
        removeJobLabelAssociation(workspaceId, jobId, label.id)
      )
      await refreshJobLabelAfterMutation(
        queryClient,
        workspaceId,
        true,
        onRefreshError ?? handleRefreshError
      )
      return response
    },
    [queryClient, workspaceId, handleRefreshError]
  )

  const retryRefresh = useCallback(async () => {
    if (!workspaceId) return false
    const refreshed = await retryJobLabelRefresh(
      queryClient,
      workspaceId,
      handleRefreshError
    )
    if (refreshed) setRefreshError('')
    return refreshed
  }, [queryClient, workspaceId, handleRefreshError])

  return {
    data: query.data,
    addToJobs,
    createLabel,
    updateLabel,
    deleteLabel,
    removeAssociation,
    retryRefresh,
    refreshError,
    onRefreshError: handleRefreshError,
  }
}
