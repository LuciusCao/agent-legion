import { useQuery } from '@tanstack/react-query'
import { fetchJobInputSources } from '../../api/runExpansionApi'

export function useJobInputSources(
  workspaceId: string | undefined,
  jobId: string | undefined,
  sourceType?: string
) {
  return useQuery({
    queryKey: ['job-input-sources', workspaceId ?? '', jobId ?? ''],
    queryFn: () => fetchJobInputSources(workspaceId!, jobId!),
    enabled:
      Boolean(workspaceId && jobId) &&
      (sourceType === undefined || sourceType === 'bundle'),
  })
}
