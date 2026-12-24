import { useCallback, useEffect, useRef } from 'react'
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
import { queryKeys } from '../lib/queryKeys'
import { useJobStore } from '../stores/jobStore'
import {
  computeFilterCounts,
  computeFilteredJobIds,
} from '../stores/job/filterLogic/incrementalFilters'
import { toJobListFilterParams } from '../stores/job/listFilterParams'
import type { JobSummary } from '../types/jobTypes'
import { getJobLabelDetails } from '../components/job/jobLabelPalette'

export type JobLabelLocalOperation = 'add' | 'update' | 'remove'

function patchJobLabel(
  job: JobSummary,
  operation: JobLabelLocalOperation,
  label: JobLabelDetail
): JobSummary {
  const details = getJobLabelDetails(job)
  const index = details.findIndex((detail) => detail.id === label.id)
  if (operation === 'add' && index >= 0) return job
  if (operation !== 'add' && index < 0) return job
  const previous = index >= 0 ? details[index] : null
  const nextLabel = { id: label.id, name: label.name, color: label.color }
  const nextDetails =
    operation === 'add'
      ? [...details, nextLabel]
      : operation === 'update'
        ? details.map((detail) => (detail.id === label.id ? nextLabel : detail))
        : details.filter((detail) => detail.id !== label.id)
  let labels = [...(job.labels ?? details.map((detail) => detail.name))]
  if (operation === 'add') labels.push(label.name)
  if (operation === 'update' && previous) {
    labels = labels.map((name) => (name === previous.name ? label.name : name))
  }
  if (operation === 'remove' && previous) {
    labels = labels.filter((name) => name !== previous.name)
  }
  return {
    ...job,
    labels: [...new Set(labels)].sort(),
    label_details: nextDetails,
  }
}

export function patchJobLabelsLocally(
  workspaceId: string,
  operation: JobLabelLocalOperation,
  label: JobLabelDetail,
  jobIds?: readonly string[]
): void {
  useJobStore.setState((state) => {
    if (state.jobsWorkspaceId !== workspaceId) return {}
    const targets = jobIds ? new Set(jobIds) : null
    let changed = false
    const jobsById = { ...state.jobsById }
    for (const [id, job] of Object.entries(state.jobsById)) {
      if (targets && !targets.has(id)) continue
      const next = patchJobLabel(job, operation, label)
      if (next !== job) {
        jobsById[id] = next
        changed = true
      }
    }
    if (!changed) return {}
    return {
      jobs: state.jobs.map((job) => jobsById[job.id] ?? job),
      jobsById,
      filteredJobIds: computeFilteredJobIds(
        state.jobIds,
        jobsById,
        state.filterConfig
      ),
      filterCounts: computeFilterCounts(
        state.jobIds,
        jobsById,
        state.filterConfig
      ),
    }
  })
}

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

function detailForLabel(
  labels: readonly JobLabelRecord[],
  labelId: string,
  fallback: { name: string; color: string }
): JobLabelDetail {
  const record = labels.find((label) => label.id === labelId)
  return record
    ? { id: record.id, name: record.name, color: record.color }
    : { id: labelId, ...fallback }
}

export function useJobLabels(workspaceId: string | undefined, enabled = true) {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: queryKeys.jobLabels(workspaceId ?? ''),
    queryFn: ({ signal }) => fetchJobLabels(workspaceId!, signal),
    enabled: enabled && Boolean(workspaceId),
  })
  const previousRef = useRef<{
    workspaceId: string
    labels: Map<string, JobLabelRecord>
  } | null>(null)

  useEffect(() => {
    const catalog = query.data
    if (!workspaceId || !catalog) return
    const current = new Map(catalog.labels.map((label) => [label.id, label]))
    const previous = previousRef.current
    if (previous?.workspaceId === workspaceId) {
      for (const old of previous.labels.values()) {
        const next = current.get(old.id)
        if (!next) patchJobLabelsLocally(workspaceId, 'remove', old)
        else if (old.name !== next.name || old.color !== next.color) {
          patchJobLabelsLocally(workspaceId, 'update', next)
        }
      }
    }
    previousRef.current = { workspaceId, labels: current }
    reconcileJobLabelFilter(workspaceId, catalog.labels)
  }, [query.data, workspaceId])

  const addToJobs = useCallback(
    async (request: BatchAddJobLabelRequest) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await batchAddJobLabel(workspaceId, request)
      const labels = await refreshCatalog(queryClient, workspaceId)
      const existing = queryClient.getQueryData<JobLabelCatalogResponse>(
        queryKeys.jobLabels(workspaceId)
      )?.labels
      const detail = detailForLabel(
        labels.length ? labels : (existing ?? []),
        response.label_id,
        {
          name: response.label,
          color: request.color ?? 'blue',
        }
      )
      patchJobLabelsLocally(workspaceId, 'add', detail, request.job_ids)
      await refreshFacets(workspaceId)
      return response
    },
    [queryClient, workspaceId]
  )

  const createLabel = useCallback(
    async (request: JobLabelCreateRequest) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await createJobLabel(workspaceId, request)
      await refreshCatalog(queryClient, workspaceId)
      await refreshFacets(workspaceId)
      return response
    },
    [queryClient, workspaceId]
  )

  const updateLabel = useCallback(
    async (labelId: string, request: JobLabelPatchRequest) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await updateJobLabel(workspaceId, labelId, request)
      await refreshCatalog(queryClient, workspaceId)
      patchJobLabelsLocally(workspaceId, 'update', response)
      reconcileJobLabelFilter(workspaceId, [
        ...(queryClient.getQueryData<JobLabelCatalogResponse>(
          queryKeys.jobLabels(workspaceId)
        )?.labels ?? []),
      ])
      await refreshFacets(workspaceId)
      return response
    },
    [queryClient, workspaceId]
  )

  const deleteLabel = useCallback(
    async (label: JobLabelRecord) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await deleteJobLabel(workspaceId, label.id)
      await refreshCatalog(queryClient, workspaceId)
      patchJobLabelsLocally(workspaceId, 'remove', label)
      await refreshFacets(workspaceId)
      return response
    },
    [queryClient, workspaceId]
  )

  const removeAssociation = useCallback(
    async (jobId: string, label: JobLabelDetail) => {
      if (!workspaceId) throw new Error('Workspace 尚未就绪。')
      const response = await removeJobLabelAssociation(
        workspaceId,
        jobId,
        label.id
      )
      await refreshCatalog(queryClient, workspaceId)
      patchJobLabelsLocally(workspaceId, 'remove', label, [jobId])
      await refreshFacets(workspaceId)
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
