export interface JobFacetsGeneration {
  workspaceId: string
  revision: number
  filterConfig: object
  id: number
}

let generation = 0
const generations = new WeakMap<object, Map<string, number>>()

export function beginJobFacetsGeneration(
  workspaceId: string,
  revision: number,
  filterConfig: object
): JobFacetsGeneration {
  generation += 1
  const key = `${workspaceId}:${revision}`
  const byRevision = generations.get(filterConfig) ?? new Map<string, number>()
  byRevision.set(key, generation)
  generations.set(filterConfig, byRevision)
  return { workspaceId, revision, filterConfig, id: generation }
}

export function isJobFacetsGenerationCurrent(
  candidate: JobFacetsGeneration
): boolean {
  const key = `${candidate.workspaceId}:${candidate.revision}`
  return generations.get(candidate.filterConfig)?.get(key) === candidate.id
}
