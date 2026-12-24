import { beforeEach, describe, expect, it } from 'vitest'
import { patchJobLabelsLocally, reconcileJobLabelFilter } from './useJobLabels'
import { createJobSummary, useJobStore } from '../stores/jobStore'
import { initialJobDataState } from '../stores/job/initialState'
import type { JobLabelRecord } from '../api/jobLabels'

const label: JobLabelRecord = {
  id: 'l1',
  workspace_id: 'ws1',
  name: '待复核',
  color: 'orange',
  job_count: 1,
  created_at: '',
  updated_at: '',
}

function seed() {
  const first = createJobSummary({
    id: 'j1',
    workspace_id: 'ws1',
    labels: ['待复核', '旧原文'],
    label_details: [
      { id: 'l1', name: '待复核', color: 'orange' },
      { id: '', name: '旧原文', color: 'blue' },
    ],
  })
  const second = createJobSummary({
    id: 'j2',
    workspace_id: 'ws1',
    labels: [],
    label_details: [],
  })
  useJobStore.getState().setJobsSnapshot('ws1', 7, [first, second])
}

beforeEach(() => {
  useJobStore.setState({
    ...initialJobDataState,
    selectedIds: new Set(),
    filterConfig: { ...initialJobDataState.filterConfig },
  })
  seed()
})

describe('patchJobLabelsLocally', () => {
  it('updates name/color globally without changing the stable filter id or revision', () => {
    useJobStore.getState().setFilterConfig({ labelId: 'l1', label: '待复核' })

    patchJobLabelsLocally('ws1', 'update', {
      id: 'l1',
      name: '已审核·复习',
      color: 'purple',
    })
    reconcileJobLabelFilter('ws1', [
      { ...label, name: '已审核·复习', color: 'purple' },
    ])

    const state = useJobStore.getState()
    expect(state.jobsById.j1.label_details).toContainEqual({
      id: 'l1',
      name: '已审核·复习',
      color: 'purple',
    })
    expect(state.jobsById.j1.labels).toEqual(['已审核·复习', '旧原文'])
    expect(state.filteredJobIds).toEqual(['j1'])
    expect(state.filterConfig).toMatchObject({
      labelId: 'l1',
      label: '已审核·复习',
    })
    expect(state.revision).toBe(7)
  })

  it('removes only the target association and recomputes filtered ids', () => {
    useJobStore.getState().setFilterConfig({ labelId: 'l1', label: '待复核' })

    patchJobLabelsLocally('ws1', 'remove', label, ['j1'])

    const state = useJobStore.getState()
    expect(state.jobsById.j1.label_details).toEqual([
      { id: '', name: '旧原文', color: 'blue' },
    ])
    expect(state.jobsById.j1.labels).toEqual(['旧原文'])
    expect(state.jobsById.j2).toEqual(
      createJobSummary({
        id: 'j2',
        workspace_id: 'ws1',
        labels: [],
        label_details: [],
      })
    )
    expect(state.filteredJobIds).toEqual([])
    expect(state.revision).toBe(7)
  })

  it('adds a stable detail once and includes a newly matching job', () => {
    useJobStore.getState().setFilterConfig({ labelId: 'l1', label: '待复核' })

    patchJobLabelsLocally('ws1', 'add', label, ['j2'])
    patchJobLabelsLocally('ws1', 'add', label, ['j2'])

    const state = useJobStore.getState()
    expect(state.jobsById.j2.label_details).toEqual([
      { id: 'l1', name: '待复核', color: 'orange' },
    ])
    expect(state.jobsById.j2.labels).toEqual(['待复核'])
    expect(state.filteredJobIds).toEqual(['j1', 'j2'])
  })

  it('ignores mutations for another workspace', () => {
    const before = useJobStore.getState().jobsById.j1
    patchJobLabelsLocally('ws2', 'update', { ...label, name: '错误写入' })
    expect(useJobStore.getState().jobsById.j1).toBe(before)
  })
})

describe('reconcileJobLabelFilter', () => {
  it('clears a deleted managed filter but preserves a legacy text filter', () => {
    useJobStore.getState().setFilterConfig({ labelId: 'l1', label: '待复核' })
    reconcileJobLabelFilter('ws1', [])
    expect(useJobStore.getState().filterConfig.labelId).toBeNull()
    expect(useJobStore.getState().filterConfig.label).toBeNull()

    useJobStore.getState().setFilterConfig({ labelId: null, label: '旧原文' })
    reconcileJobLabelFilter('ws1', [label])
    expect(useJobStore.getState().filterConfig.label).toBe('旧原文')
  })
})
