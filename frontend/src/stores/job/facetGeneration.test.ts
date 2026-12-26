import { describe, expect, it } from 'vitest'
import {
  beginJobFacetsGeneration,
  isJobFacetsGenerationCurrent,
  jobFacetsGenerationWorkspaceCountForTests,
} from './facetGeneration'

describe('facetGeneration bounded history', () => {
  it('keeps only the current revision per workspace/filter after many revisions', () => {
    const filter = {}
    let latest = beginJobFacetsGeneration('ws1', 1, filter)
    for (let revision = 2; revision <= 1000; revision += 1) {
      latest = beginJobFacetsGeneration('ws1', revision, filter)
    }

    expect(jobFacetsGenerationWorkspaceCountForTests(filter)).toBe(1)
    expect(isJobFacetsGenerationCurrent(latest)).toBe(true)
    expect(
      isJobFacetsGenerationCurrent(
        beginJobFacetsGeneration('ws1', 1000, filter)
      )
    ).toBe(true)
  })

  it('rejects an older revision and an older generation in the same revision', () => {
    const filter = {}
    const oldRevision = beginJobFacetsGeneration('ws1', 1, filter)
    const current = beginJobFacetsGeneration('ws1', 2, filter)
    const olderSameRevision = beginJobFacetsGeneration('ws1', 2, filter)
    const latest = beginJobFacetsGeneration('ws1', 2, filter)

    expect(isJobFacetsGenerationCurrent(oldRevision)).toBe(false)
    expect(isJobFacetsGenerationCurrent(olderSameRevision)).toBe(false)
    expect(isJobFacetsGenerationCurrent(current)).toBe(false)
    expect(isJobFacetsGenerationCurrent(latest)).toBe(true)
  })

  it('does not evict another workspace or filter object on revision advance', () => {
    const filterA = {}
    const filterB = {}
    const oldA = beginJobFacetsGeneration('ws1', 1, filterA)
    const workspaceB = beginJobFacetsGeneration('ws2', 1, filterA)
    const otherFilter = beginJobFacetsGeneration('ws1', 1, filterB)
    const currentA = beginJobFacetsGeneration('ws1', 2, filterA)

    expect(isJobFacetsGenerationCurrent(oldA)).toBe(false)
    expect(isJobFacetsGenerationCurrent(currentA)).toBe(true)
    expect(isJobFacetsGenerationCurrent(workspaceB)).toBe(true)
    expect(isJobFacetsGenerationCurrent(otherFilter)).toBe(true)
    expect(jobFacetsGenerationWorkspaceCountForTests(filterA)).toBe(2)
    expect(jobFacetsGenerationWorkspaceCountForTests(filterB)).toBe(1)

    const currentB = beginJobFacetsGeneration('ws2', 2, filterA)
    expect(isJobFacetsGenerationCurrent(currentB)).toBe(true)
    expect(isJobFacetsGenerationCurrent(currentA)).toBe(true)
    expect(isJobFacetsGenerationCurrent(otherFilter)).toBe(true)
    expect(jobFacetsGenerationWorkspaceCountForTests(filterA)).toBe(2)
  })
})
