import type {
  JobFacetsGeneration,
  JobFacetsGenerationSlot,
} from './facetGenerationTypes'

export type { JobFacetsGeneration } from './facetGenerationTypes'

let generation = 0
const generations = new WeakMap<object, Map<string, JobFacetsGenerationSlot>>()

export function beginJobFacetsGeneration(
  workspaceId: string,
  revision: number,
  filterConfig: object
): JobFacetsGeneration {
  generation += 1
  const byWorkspace =
    generations.get(filterConfig) ?? new Map<string, JobFacetsGenerationSlot>()
  byWorkspace.set(workspaceId, { revision, id: generation })
  generations.set(filterConfig, byWorkspace)
  return { workspaceId, revision, filterConfig, id: generation }
}

export function isJobFacetsGenerationCurrent(
  candidate: JobFacetsGeneration
): boolean {
  const current = generations
    .get(candidate.filterConfig)
    ?.get(candidate.workspaceId)
  return current?.revision === candidate.revision && current.id === candidate.id
}

export function jobFacetsGenerationWorkspaceCountForTests(
  filterConfig: object
): number {
  return generations.get(filterConfig)?.size ?? 0
}
