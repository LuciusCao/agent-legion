import { api } from './core'
import type { components } from '../generated/api'
import { toErrorMessage } from '../lib/queryError'

export type JobLabelCatalogResponse =
  components['schemas']['JobLabelCatalogResponse']
export type JobLabelRecord = components['schemas']['JobLabelRecordResponse']
export type JobLabelDetail = components['schemas']['JobLabelDetailResponse']
export type JobLabelColor = JobLabelRecord['color']
export type JobLabelCreateRequest =
  components['schemas']['JobLabelCreateRequest']
export type JobLabelPatchRequest = components['schemas']['JobLabelPatchRequest']
export type BatchAddJobLabelRequest =
  components['schemas']['BatchAddJobLabelRequest']
export type BatchAddJobLabelResponse =
  components['schemas']['BatchAddJobLabelResponse']
export type JobLabelDeleteResponse =
  components['schemas']['JobLabelDeleteResponse']
export type JobLabelAssociationDeleteResponse =
  components['schemas']['JobLabelAssociationDeleteResponse']

function workspacePath(workspaceId: string): string {
  return `/api/workspaces/${encodeURIComponent(workspaceId)}`
}

export async function fetchJobLabels(
  workspaceId: string,
  signal?: AbortSignal
): Promise<JobLabelCatalogResponse> {
  return api(`${workspacePath(workspaceId)}/job-labels`, { signal })
}

export async function createJobLabel(
  workspaceId: string,
  request: JobLabelCreateRequest
): Promise<JobLabelRecord> {
  return api(`${workspacePath(workspaceId)}/job-labels`, {
    method: 'POST',
    body: JSON.stringify(request),
  })
}

export async function updateJobLabel(
  workspaceId: string,
  labelId: string,
  request: JobLabelPatchRequest
): Promise<JobLabelRecord> {
  return api(
    `${workspacePath(workspaceId)}/job-labels/${encodeURIComponent(labelId)}`,
    { method: 'PATCH', body: JSON.stringify(request) }
  )
}

export async function deleteJobLabel(
  workspaceId: string,
  labelId: string
): Promise<JobLabelDeleteResponse> {
  return api(
    `${workspacePath(workspaceId)}/job-labels/${encodeURIComponent(labelId)}`,
    { method: 'DELETE' }
  )
}

export async function batchAddJobLabel(
  workspaceId: string,
  request: BatchAddJobLabelRequest
): Promise<BatchAddJobLabelResponse> {
  return api(`${workspacePath(workspaceId)}/jobs/batch-add-label`, {
    method: 'POST',
    body: JSON.stringify(request),
  })
}

export async function removeJobLabelAssociation(
  workspaceId: string,
  jobId: string,
  labelId: string
): Promise<JobLabelAssociationDeleteResponse> {
  return api(
    `${workspacePath(workspaceId)}/jobs/${encodeURIComponent(jobId)}/labels/${encodeURIComponent(labelId)}`,
    { method: 'DELETE' }
  )
}

export function jobLabelErrorMessage(error: unknown): string {
  const status =
    typeof error === 'object' && error !== null && 'status' in error
      ? (error as { status?: unknown }).status
      : undefined
  if (status === 409) {
    return 'Workspace 中已存在精确同名标签，请改用唯一名称；不会自动合并或转移关联。'
  }
  if (status === 403) {
    return '当前为只读权限或编辑权限已被撤销，无法修改标签。'
  }
  if (status === 404) {
    return '标签或任务已不存在，请刷新后重试。'
  }
  return toErrorMessage(error)
}
