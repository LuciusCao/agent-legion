import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { pageSubtitle } from './jobDetailTitle'
import type { JobDetail } from '../../types/jobTypes'
import type { JobInputSourcesResponse } from '../../api/runExpansionApi'

const job = {
  source_id: 'ordinary-source',
  source_type: 'bundle',
  workflow_version: 1,
} as JobDetail['job']

describe('pageSubtitle expansion lineage', () => {
  it('shows public source identity instead of target bundle/material identities', () => {
    const lineage = {
      job_id: 'target-job',
      run_id: 'run',
      params: {},
      sources: [
        {
          source_workspace_id: 'source-workspace',
          source_package_id: 7,
          source_package_item_id: 'item',
          source_job_id: 'source-job',
          source_workflow_revision_id: 'revision',
          source_node_key: 'produce',
          source_artifact_name: 'source_result.json',
          source_artifact_version: 'v1',
          source_content_hash: 'hash',
          target_bundle_id: 'hidden-bundle-id',
          target_material_id: 'hidden-material-id',
          target_content_hash: 'hash',
        },
      ],
    } as JobInputSourcesResponse
    const { container } = render(<>{pageSubtitle(job, lineage)}</>)

    expect(screen.getByText(/source-workspace/)).toBeInTheDocument()
    expect(screen.getByText(/发布包 #7/)).toBeInTheDocument()
    expect(container.textContent).not.toContain('hidden-bundle-id')
    expect(container.textContent).not.toContain('hidden-material-id')
    expect(container.textContent).not.toContain('ordinary-source')
  })

  it('keeps the ordinary source subtitle when no expansion lineage exists', () => {
    const { container } = render(
      <>
        {pageSubtitle(job, {
          job_id: 'job',
          run_id: 'run',
          params: {},
          sources: [],
        } as JobInputSourcesResponse)}
      </>
    )
    expect(container.textContent).toContain('ordinary-source')
  })
})
