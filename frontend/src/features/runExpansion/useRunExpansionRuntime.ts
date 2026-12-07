import { useQuery } from '@tanstack/react-query'
import { fetchRunExpansionRuntime } from '../../api/runExpansionApi'

export function useRunExpansionRuntime(
  workspaceId: string | undefined,
  enabled = true
) {
  return useQuery({
    queryKey: ['run-expansion-runtime', workspaceId ?? ''],
    queryFn: () => fetchRunExpansionRuntime(workspaceId!),
    enabled: Boolean(workspaceId) && enabled,
  })
}
