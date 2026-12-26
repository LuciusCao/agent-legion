import { useMemo } from 'react'
import { useParams } from 'react-router-dom'
import {
  makeSelectNodeOptions,
  selectWorkflowVersionOptions,
  useJobStore,
  type FilterCounts,
  type JobFilterConfig,
} from '../../stores/jobStore'
import type { WorkflowDefinitionRecord } from '../../types'
import { WorkflowVersionFilter } from '../WorkflowVersionFilter'
import { JobFilterBarChips } from './JobFilterBarChips'
import { JobStatusFilter } from './JobStatusFilter'
import { JobPausedFilter } from './JobPausedFilter'
import { JobNodeFilter } from './JobNodeFilter'
import { JobSearchFilter } from './JobSearchFilter'
import { JobLabelFilter } from './JobLabelFilter'
import { JobLabelManagementAction } from './JobLabelManagementDialog'
import { useJobFilterActiveFilters } from '../useJobFilterActiveFilters'
import styles from './JobFilterBar.module.css'

export interface JobFilterBarProps {
  filterConfig: JobFilterConfig
  counts: FilterCounts
  workflowDefinition: WorkflowDefinitionRecord | null
  onChange: (config: Partial<JobFilterConfig>) => void
}

export function JobFilterBar({
  filterConfig,
  counts,
  workflowDefinition,
  onChange,
}: JobFilterBarProps) {
  const { workspaceId } = useParams<{ workspaceId: string }>()
  const selectNodeOptions = useMemo(
    () => makeSelectNodeOptions(workflowDefinition),
    [workflowDefinition]
  )
  const nodeOptions = useJobStore(selectNodeOptions)
  const versionOptions = useJobStore(selectWorkflowVersionOptions)

  const activeFilters = [
    ...useJobFilterActiveFilters(filterConfig, nodeOptions, onChange),
  ]
  if (filterConfig.label) {
    activeFilters.push({
      label: `标签: ${filterConfig.label}`,
      onDelete: () => onChange({ labelId: null, label: null }),
    })
  }

  return (
    <div className={styles.panel}>
      <div className={styles.row}>
        <JobStatusFilter
          value={filterConfig.status}
          counts={counts.status}
          className={styles.control}
          onChange={(status) => onChange({ status })}
        />

        <div className={styles.workflowVersionControl}>
          <WorkflowVersionFilter
            value={filterConfig.workflowVersion}
            counts={counts.workflowVersion}
            versionOptions={versionOptions}
            onChange={(workflowVersion) => onChange({ workflowVersion })}
          />
        </div>

        <JobNodeFilter
          value={filterConfig.activeNodeKey}
          counts={counts.activeNodeKey}
          options={nodeOptions}
          className={styles.control}
          onChange={(activeNodeKey) => onChange({ activeNodeKey })}
        />

        <JobPausedFilter
          value={filterConfig.paused}
          className={styles.control}
          onChange={(paused) => onChange({ paused })}
        />

        <JobLabelFilter
          workspaceId={workspaceId}
          valueId={filterConfig.labelId}
          value={filterConfig.label}
          className={styles.control}
          onChange={(labelId, label) => onChange({ labelId, label })}
        />

        <JobSearchFilter
          value={filterConfig.search}
          onChange={(search) => onChange({ search })}
        />

        <JobLabelManagementAction workspaceId={workspaceId} />
      </div>

      <JobFilterBarChips filters={activeFilters} />
    </div>
  )
}
