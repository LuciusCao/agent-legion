import { useEffect } from 'react'
import type { JobDetail } from '../../types/jobTypes'
import { JobInputSourcesPanel } from '../../features/runExpansion/JobInputSourcesPanel'
import { useJobInputSources } from '../../features/runExpansion/useJobInputSources'
import { useUiStore } from '../../stores/uiStore'
import { pageSubtitle } from './jobDetailTitle'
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
  const setPageSubtitle = useUiStore((state) => state.setPageSubtitle)
  const inputSourcesQuery = useJobInputSources(
    workspaceId,
    jobId,
    detail?.job.source_type
  )
  useEffect(() => {
    if (detail)
      setPageSubtitle(pageSubtitle(detail.job, inputSourcesQuery.data))
  }, [detail, inputSourcesQuery.data, setPageSubtitle])
  return (
    <>
      {workspaceId && (
        <JobInputSourcesPanel
          workspaceId={workspaceId}
          jobId={jobId}
          sourceType={detail?.job.source_type}
        />
      )}
      <EntityPanel detail={detail} jobId={jobId} workspaceId={workspaceId} />
    </>
  )
}
