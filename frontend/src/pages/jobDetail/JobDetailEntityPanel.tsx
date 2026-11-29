import type { JobDetail } from '../../types/jobTypes'
import { JobInputSourcesPanel } from '../../features/runExpansion/JobInputSourcesPanel'
import { EntityPanel } from './EntityPanel'

export function JobDetailEntityPanel({
  detail,
  jobId,
  workspaceId,
}: {
  detail: JobDetail | null | undefined
  jobId: string
  workspaceId?: string
}) {
  return (
    <>
      {workspaceId && (
        <JobInputSourcesPanel workspaceId={workspaceId} jobId={jobId} />
      )}
      <EntityPanel detail={detail} jobId={jobId} workspaceId={workspaceId} />
    </>
  )
}
