export interface JobFacetsGenerationSlot {
  revision: number
  id: number
}

export interface JobFacetsGeneration extends JobFacetsGenerationSlot {
  workspaceId: string
  filterConfig: object
}
