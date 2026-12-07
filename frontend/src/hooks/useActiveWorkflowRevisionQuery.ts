import { useQuery } from '@tanstack/react-query'
import { fetchActiveWorkflowRevision } from '../api'
import { extraQueryKeys } from '../lib/queryKeysExtra'
import type { ActiveWorkflowRevisionResponse } from '../types'

export function activeWorkflowRevisionQueryOptions(
  workspaceId: string | null | undefined,
  enabled = true
) {
  return {
    queryKey: extraQueryKeys.workflowDefinition(workspaceId ?? ''),
    queryFn: async (): Promise<ActiveWorkflowRevisionResponse | null> => {
      try {
        return await fetchActiveWorkflowRevision(workspaceId!)
      } catch (error) {
        if ((error as { status?: unknown }).status === 404) return null
        throw error
      }
    },
    enabled: Boolean(workspaceId) && enabled,
  } as const
}

export function useActiveWorkflowRevisionQuery(
  workspaceId: string | null | undefined,
  enabled = true
) {
  return useQuery(activeWorkflowRevisionQueryOptions(workspaceId, enabled))
}
