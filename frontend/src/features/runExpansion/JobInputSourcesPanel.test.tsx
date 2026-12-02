import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { JobInputSourcesPanel } from './JobInputSourcesPanel'
import { fetchJobInputSources } from '../../api/runExpansionApi'
import { TestQueryProvider } from '../../testing/testQueryClient'

vi.mock('../../api/runExpansionApi', () => ({
  fetchJobInputSources: vi.fn(),
}))

const mockFetch = vi.mocked(fetchJobInputSources)

function renderPanel() {
  return render(
    <TestQueryProvider>
      <JobInputSourcesPanel workspaceId="target" jobId="job-target" />
    </TestQueryProvider>
  )
}

describe('JobInputSourcesPanel', () => {
  beforeEach(() => mockFetch.mockReset())

  it('shows params and source lineage while hiding internal target identities', async () => {
    mockFetch.mockResolvedValue({
      job_id: 'job-target',
      run_id: 'run-target',
      item_index: 4,
      params: { variant: 'v-b', ordinal: 1 },
      sources: [
        {
          source_workspace_id: 'source',
          source_package_id: 7,
          source_package_item_id: 'package-item-1',
          source_job_id: 'source-job-1',
          source_workflow_revision_id: 'revision-1',
          source_node_key: 'publish',
          source_artifact_name: 'result.json',
          source_artifact_version: 'artifact-version-1',
          source_content_hash: 'abc123',
          target_bundle_id: 'internal-bundle-id',
          target_material_id: 'internal-material-id',
          target_content_hash: 'abc123',
        },
      ],
    } as never)
    const { container } = renderPanel()

    expect(await screen.findByText('输入与来源')).toBeInTheDocument()
    expect(screen.getByText('条目 #5')).toBeInTheDocument()
    expect(screen.getByText(/"variant": "v-b"/)).toBeInTheDocument()
    expect(screen.getByText('#7 / source-job-1')).toBeInTheDocument()
    expect(screen.getByText('revision-1')).toBeInTheDocument()
    expect(screen.getByText('接收字节与来源一致')).toBeInTheDocument()
    expect(container.textContent).not.toContain('internal-bundle-id')
    expect(container.textContent).not.toContain('internal-material-id')
  })

  it('stays hidden for an ordinary job with no params or sources', async () => {
    mockFetch.mockResolvedValue({
      job_id: 'job-target',
      run_id: 'run-target',
      item_index: null,
      params: {},
      sources: [],
    } as never)
    const { container } = renderPanel()
    await vi.waitFor(() => expect(mockFetch).toHaveBeenCalledOnce())
    await vi.waitFor(() => expect(container).toBeEmptyDOMElement())
  })
})
