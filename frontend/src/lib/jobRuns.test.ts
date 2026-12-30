import { describe, it, expect } from 'vitest'
import { filterRelevantRuns, runStartedAtOrAfter } from './jobRuns'

const nodes = [
  { node_key: 'a', created_at: '2026-06-10T08:00:00Z' },
  { node_key: 'b', created_at: '2026-06-10T08:00:00Z' },
]

describe('filterRelevantRuns', () => {
  it('keeps runs that started at or after the node was created', () => {
    const runs = [
      { node_key: 'a', started_at: '2026-06-10T08:00:00Z' },
      { node_key: 'a', started_at: '2026-06-10T08:00:01Z' },
    ]
    expect(filterRelevantRuns(runs, nodes)).toEqual(runs)
  })

  it('drops runs that predate the current node incarnation', () => {
    const runs = [
      { node_key: 'a', started_at: '2026-06-09T08:00:00Z' },
      { node_key: 'a', started_at: '2026-06-10T08:00:00Z' },
    ]
    expect(filterRelevantRuns(runs, nodes)).toEqual([runs[1]])
  })

  it('handles SQLite current_timestamp format', () => {
    const sqliteNodes = [{ node_key: 'a', created_at: '2026-06-10 08:00:00' }]
    const runs = [
      { node_key: 'a', started_at: '2026-06-09T08:00:00Z' },
      { node_key: 'a', started_at: '2026-06-10T08:00:00Z' },
    ]
    expect(filterRelevantRuns(runs, sqliteNodes)).toEqual([runs[1]])
  })

  it('matches DagGraphNode shape using key instead of node_key', () => {
    const dagNodes = [{ key: 'a', created_at: '2026-06-10T08:00:00Z' }]
    const runs = [
      { node_key: 'a', started_at: '2026-06-09T08:00:00Z' },
      { node_key: 'a', started_at: '2026-06-10T08:00:00Z' },
    ]
    expect(filterRelevantRuns(runs, dagNodes)).toEqual([runs[1]])
  })

  it('keeps runs whose node has no created_at to stay backward compatible', () => {
    const runs = [{ node_key: 'a', started_at: '2026-06-09T08:00:00Z' }]
    expect(
      filterRelevantRuns(runs, [
        { node_key: 'a', created_at: undefined as unknown as string },
      ])
    ).toEqual(runs)
  })
})

describe('runStartedAtOrAfter', () => {
  it('includes the equal timestamp boundary and rejects older or unknown times', () => {
    const run = { node_key: 'a', started_at: '2026-07-01T00:00:03Z' }
    expect(runStartedAtOrAfter(run, '2026-07-01T00:00:03Z')).toBe(true)
    expect(runStartedAtOrAfter(run, '2026-07-01T00:00:04Z')).toBe(false)
    expect(runStartedAtOrAfter(run, 'not-a-time')).toBe(false)
    expect(runStartedAtOrAfter(undefined, '2026-07-01T00:00:03Z')).toBe(false)
  })
})
