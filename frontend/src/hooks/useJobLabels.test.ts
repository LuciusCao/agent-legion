import { beforeEach, describe, expect, it } from 'vitest'
import { reconcileJobLabelFilter } from './useJobLabels'
import { useJobStore } from '../stores/jobStore'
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

beforeEach(() => {
  useJobStore.setState({
    ...initialJobDataState,
    selectedIds: new Set(),
    jobsWorkspaceId: 'ws1',
    filterConfig: { ...initialJobDataState.filterConfig },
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
