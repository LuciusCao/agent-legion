import { fetchJobFacets } from '../../../api'
import type { JobFacetsResponse } from '../../../types/jobTypes'
import { toJobListFilterParams } from '../listFilterParams'
import type { JobFilterConfig } from '../filterConfig'
import {
  beginJobFacetsGeneration,
  isJobFacetsGenerationCurrent,
} from '../facetGeneration'

interface RefreshFirstPageFacetsOptions {
  workspaceId: string
  filterConfig: JobFilterConfig
  revision: number
  isCurrent: () => boolean
  get: () => { filterConfig: JobFilterConfig; revision: number }
  setFacets: (facets: JobFacetsResponse) => void
}

export async function loadRefreshFirstPageFacets({
  workspaceId,
  filterConfig,
  revision,
  isCurrent,
  get,
  setFacets,
}: RefreshFirstPageFacetsOptions): Promise<void> {
  const generation = beginJobFacetsGeneration(
    workspaceId,
    revision,
    filterConfig
  )
  const facets = await fetchJobFacets(
    workspaceId,
    toJobListFilterParams(filterConfig)
  ).catch(() => null)
  if (
    !facets ||
    !isCurrent() ||
    !isJobFacetsGenerationCurrent(generation) ||
    get().filterConfig !== filterConfig ||
    get().revision !== revision
  ) {
    return
  }
  setFacets(facets)
}
