let generation = 0

export function beginJobFacetsGeneration(): number {
  generation += 1
  return generation
}

export function isJobFacetsGenerationCurrent(candidate: number): boolean {
  return candidate === generation
}
