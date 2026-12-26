import { fetchJobFacets } from '../api'
import { toJobListFilterParams, useJobStore } from '../stores/jobStore'
import {
  beginJobFacetsGeneration,
  isJobFacetsGenerationCurrent,
} from '../stores/job/facetGeneration'

/**
 * Best-effort facet refresh: filter counts and options derive from server
 * facets, so keep them fresh after job patch batches without refetching the
 * job list. Callers debounce this alongside the workspace stats refresh.
 */
export async function refreshJobFacets(
  workspaceId: string,
  statsOnly: boolean,
  isInactive: () => boolean
): Promise<boolean> {
  if (statsOnly) return false
  const state = useJobStore.getState()
  if (state.jobsWorkspaceId !== workspaceId) return false
  const filterConfig = state.filterConfig
  const revision = state.revision
  const generation = beginJobFacetsGeneration(
    workspaceId,
    revision,
    filterConfig
  )
  try {
    const facets = await fetchJobFacets(
      workspaceId,
      toJobListFilterParams(filterConfig)
    )
    const current = useJobStore.getState()
    if (
      isInactive() ||
      !isJobFacetsGenerationCurrent(generation) ||
      current.jobsWorkspaceId !== workspaceId ||
      current.filterConfig !== filterConfig ||
      current.revision !== revision
    )
      return false
    current.setFacets(workspaceId, facets)
    return true
  } catch {
    // Keep the previous facets on failure; the next refresh retries.
    return false
  }
}
