import { api } from './core'
import type { components } from '../generated/api'

type S = components['schemas']

export type StudioAccessibleWorkspace = S['StudioAgentAccessibleWorkspace']
export type StudioAccessibleWorkspacesResponse =
  S['StudioAgentAccessibleWorkspacesResponse']
export type StudioActionRequest = S['StudioAgentActionRequestRecord']
export type StudioActionRequestResponse = S['StudioAgentActionRequestResponse']
export type StudioTargetWorkflow = S['StudioAgentTargetActiveWorkflowResponse']
export type StudioExpansionItems = S['StudioAgentRunExpansionItemsResponse']

const homePath = (workspaceId: string) =>
  `/api/workspaces/${encodeURIComponent(workspaceId)}/studio-chat`
export const studioAgentTargetPath = (workspaceId: string, targetId: string) =>
  `${homePath(workspaceId)}/target-workspaces/${encodeURIComponent(targetId)}`

export function fetchStudioAccessibleWorkspaces(
  workspaceId: string,
  signal?: AbortSignal,
  sessionId?: string
): Promise<StudioAccessibleWorkspacesResponse> {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : ''
  return api(`${homePath(workspaceId)}/accessible-workspaces${query}`, {
    signal,
  })
}

export function fetchStudioTargetWorkflow(
  workspaceId: string,
  targetId: string,
  signal?: AbortSignal
): Promise<StudioTargetWorkflow> {
  return api(
    `${studioAgentTargetPath(workspaceId, targetId)}/workflow/active`,
    { signal }
  )
}

export function fetchStudioActionRequest(
  workspaceId: string,
  requestId: string,
  signal?: AbortSignal
): Promise<StudioActionRequestResponse> {
  return api(
    `${homePath(workspaceId)}/action-requests/${encodeURIComponent(requestId)}`,
    { signal }
  )
}

export function confirmStudioActionRequest(
  request: StudioActionRequest,
  confirmationKey: string
): Promise<StudioActionRequestResponse> {
  return api(
    `/api/studio-agent/action-requests/${encodeURIComponent(request.id)}/confirm`,
    {
      method: 'POST',
      timeoutMs: null,
      body: JSON.stringify({
        expected_payload_hash: request.payload_hash,
        expected_version: request.version,
        confirmation_key: confirmationKey,
      }),
    }
  )
}

export function cancelStudioActionRequest(
  request: StudioActionRequest
): Promise<StudioActionRequestResponse> {
  return api(
    `/api/studio-agent/action-requests/${encodeURIComponent(request.id)}/cancel`,
    {
      method: 'POST',
      body: JSON.stringify({
        expected_payload_hash: request.payload_hash,
        expected_version: request.version,
      }),
    }
  )
}

export function fetchStudioExpansionItems(
  workspaceId: string,
  targetId: string,
  runId: string,
  options: { cursor?: number; limit?: number; signal?: AbortSignal } = {}
): Promise<StudioExpansionItems> {
  const params = new URLSearchParams({
    cursor: String(options.cursor ?? 0),
    limit: String(options.limit ?? 100),
  })
  return api(
    `${studioAgentTargetPath(workspaceId, targetId)}/runs/${encodeURIComponent(runId)}/items?${params}`,
    { signal: options.signal }
  )
}
