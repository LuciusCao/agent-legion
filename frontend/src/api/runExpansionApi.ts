import type { components } from '../generated/api'
import { api } from './core'

type ApiSchemas = components['schemas']

export type RunExpansionItemsResponse = ApiSchemas['RunExpansionItemsResponse']
export type JobInputSourcesResponse = ApiSchemas['JobInputSourcesResponse']
export type MaterialProvenanceResponse =
  ApiSchemas['MaterialProvenanceResponse']
export type RunExpansionRuntimeResponse =
  ApiSchemas['RunExpansionRuntimeResponse']
export type RunExpansionRuntimeNodeResponse =
  ApiSchemas['RunExpansionRuntimeNodeResponse']
export type WorkflowRunExpansionResponse =
  ApiSchemas['WorkflowRunExpansionResponse']

const workspacePath = (workspaceId: string) =>
  `/api/workspaces/${encodeURIComponent(workspaceId)}`

export function fetchRunExpansionRuntime(
  workspaceId: string
): Promise<RunExpansionRuntimeResponse> {
  return api<RunExpansionRuntimeResponse>(
    `${workspacePath(workspaceId)}/run-expansion`
  )
}

export function fetchRunExpansionItems(
  workspaceId: string,
  runId: string,
  options: { cursor?: number; limit?: number } = {}
): Promise<RunExpansionItemsResponse> {
  const params = new URLSearchParams({
    cursor: String(options.cursor ?? 0),
    limit: String(options.limit ?? 100),
  })
  return api<RunExpansionItemsResponse>(
    `${workspacePath(workspaceId)}/runs/${encodeURIComponent(runId)}/items?${params}`
  )
}

export function fetchJobInputSources(
  workspaceId: string,
  jobId: string
): Promise<JobInputSourcesResponse> {
  return api<JobInputSourcesResponse>(
    `${workspacePath(workspaceId)}/jobs/${encodeURIComponent(jobId)}/input-sources`
  )
}

export function fetchPackageShareProvenance(
  workspaceId: string,
  materialId: string,
  signal?: AbortSignal
): Promise<MaterialProvenanceResponse> {
  return api<MaterialProvenanceResponse>(
    `${workspacePath(workspaceId)}/materials/${encodeURIComponent(materialId)}/package-share-provenance`,
    { signal }
  )
}
