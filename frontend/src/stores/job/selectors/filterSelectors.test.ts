import { describe, it, expect, beforeEach } from 'vitest'
import { useJobStore } from '../index'
import { selectFilteredJobIds, selectFilterCounts } from './filterSelectors'
import { createJobSummary } from '../actions/testHelpers'

describe('filterSelectors', () => {
  beforeEach(() => {
    useJobStore.setState({
      jobs: [],
      jobsById: {},
      jobIds: [],
      jobIndexById: {},
      revision: 0,
      filteredJobIds: [],
      filterCounts: {
        status: {},
        workflowVersion: {},
        activeNodeKey: {},
      },
      jobsWorkspaceId: null,
    })
  })

  it('recomputes filtered ids when an updated job no longer matches', () => {
    const store = useJobStore.getState()
    store.setJobsSnapshot('ws1', 1, [
      createJobSummary({ id: 'j1', status: 'pending' }),
      createJobSummary({ id: 'j2', status: 'pending' }),
    ])
    store.setFilterConfig({ status: 'pending' })

    const first = selectFilteredJobIds(useJobStore.getState())
    expect(first).toEqual(['j1', 'j2'])

    store.applyJobPatchBatch(
      'ws1',
      2,
      [createJobSummary({ id: 'j1', status: 'running' })],
      []
    )

    const second = selectFilteredJobIds(useJobStore.getState())
    expect(second).not.toBe(first)
    expect(second).toEqual(['j2'])
  })

  it('recomputes filtered ids when jobs are added', () => {
    const store = useJobStore.getState()
    store.setJobsSnapshot('ws1', 1, [
      createJobSummary({ id: 'j1', status: 'pending' }),
    ])

    const first = selectFilteredJobIds(useJobStore.getState())

    store.applyJobPatchBatch(
      'ws1',
      2,
      [createJobSummary({ id: 'j2', status: 'pending' })],
      []
    )

    const second = selectFilteredJobIds(useJobStore.getState())
    expect(second).not.toBe(first)
    expect(second).toContain('j2')
  })

  it('recomputes filter counts when job content changes', () => {
    const store = useJobStore.getState()
    store.setJobsSnapshot('ws1', 1, [
      createJobSummary({ id: 'j1', status: 'pending' }),
      createJobSummary({ id: 'j2', status: 'pending' }),
    ])

    const first = selectFilterCounts(useJobStore.getState())
    expect(first.status.pending).toBe(2)

    store.applyJobPatchBatch(
      'ws1',
      2,
      [createJobSummary({ id: 'j1', status: 'running' })],
      []
    )

    const second = selectFilterCounts(useJobStore.getState())
    expect(second).not.toBe(first)
    expect(second.status.pending).toBe(1)
  })

  it('caches filtered ids for identical content and filter', () => {
    const store = useJobStore.getState()
    store.setJobsSnapshot('ws1', 1, [
      createJobSummary({ id: 'j1', status: 'pending' }),
    ])

    const first = selectFilteredJobIds(useJobStore.getState())
    const second = selectFilteredJobIds(useJobStore.getState())
    expect(second).toBe(first)
  })
})

describe('job label filters', () => {
  const config = {
    status: null,
    search: '',
    workflowVersion: null,
    activeNodeKey: null,
    paused: null,
    labelId: 'l1',
    label: '待复核',
  }
  const managed = createJobSummary({
    id: 'managed',
    label_details: [{ id: 'l1', name: '待复核', color: 'orange' }],
    labels: ['待复核'],
  })
  const sameNameOtherId = createJobSummary({
    id: 'other',
    label_details: [{ id: 'l2', name: '待复核', color: 'pink' }],
    labels: ['待复核'],
  })

  it('uses stable label_id locally while the request keeps single text-name semantics', async () => {
    const { passesFilters } = await import('../filterLogic/passesFilters')
    const { toJobListFilterParams } = await import('../listFilterParams')

    expect(passesFilters(managed, config)).toBe(true)
    expect(passesFilters(sameNameOtherId, config)).toBe(false)
    expect(toJobListFilterParams(config)).toMatchObject({ label: '待复核' })
    expect(toJobListFilterParams(config)).not.toHaveProperty('labelId')
    expect(toJobListFilterParams(config)).not.toHaveProperty('label_id')
    expect(
      toJobListFilterParams({ ...config, labelId: null, label: null })
    ).not.toHaveProperty('label')
  })

  it('matches legacy原文 by exact name and mirrors backend payload matching', async () => {
    const { passesFilters } = await import('../filterLogic/passesFilters')
    const { matchesFilterPayload } =
      await import('../filterLogic/matchesFilterPayload')
    const legacy = createJobSummary({
      id: 'legacy',
      label_details: [{ id: '', name: '旧原文', color: 'blue' }],
      labels: ['旧原文'],
    })

    expect(
      passesFilters(legacy, { ...config, labelId: null, label: '旧原文' })
    ).toBe(true)
    expect(
      passesFilters(legacy, { ...config, labelId: null, label: '旧' })
    ).toBe(false)
    expect(
      matchesFilterPayload(managed, {
        label: '待复核',
        workflow_version_none: false,
      })
    ).toBe(true)
    expect(
      matchesFilterPayload(managed, {
        label: '待',
        workflow_version_none: false,
      })
    ).toBe(false)
  })
})
