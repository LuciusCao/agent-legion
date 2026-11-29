import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { WorkspaceRunDialog } from './WorkspaceRunDialog'
import { api, createRunAsync, fetchActiveWorkflowRevision } from '../api'
import { fetchSharedResourceRunConfirmation } from '../api/sharedResources'
import { fetchPackageShareProvenance } from '../api/runExpansionApi'
import { useWorkspaceSettingsQuery } from '../hooks/useWorkspaceSettingsQuery'
import { useTaskCenterStore } from '../stores/taskCenterStore'
import { TestQueryProvider } from '../testing/testQueryClient'

vi.mock('../api', () => ({
  api: vi.fn(),
  createRunAsync: vi.fn(),
  fetchActiveWorkflowRevision: vi.fn(),
}))
vi.mock('../api/sharedResources', () => ({
  fetchSharedResourceRunConfirmation: vi.fn(),
}))
vi.mock('../api/runExpansionApi', () => ({
  fetchPackageShareProvenance: vi.fn(),
}))
vi.mock('../hooks/useWorkspaceSettingsQuery', () => ({
  useWorkspaceSettingsQuery: vi.fn(),
}))

const mockApi = vi.mocked(api)
const mockCreate = vi.mocked(createRunAsync)
const mockRevision = vi.mocked(fetchActiveWorkflowRevision)
const mockProvenance = vi.mocked(fetchPackageShareProvenance)
const mockSettings = vi.mocked(useWorkspaceSettingsQuery)

const settingsSnapshot = {
  workspaceName: 'Target',
  workspaceDescription: '',
  settings: {
    nodeConfig: { prepare: { variant_count: 3 } },
    nodeConfigSchemas: {
      prepare: {
        type: 'object' as const,
        properties: {
          variant_count: {
            type: 'integer' as const,
            default: 3,
            minimum: 1,
            maximum: 9,
          },
        },
      },
    },
  },
  executionConfiguration: {},
  agentRoutes: [],
}

describe('WorkspaceRunDialog expansion flow', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useTaskCenterStore.setState({ acceptedNotice: null })
    mockRevision.mockResolvedValue({
      definition_yaml: `
key: target
nodes:
  start:
    type: start
    accepted_item_types: [material]
    run_expansion: {node: prepare, artifact: run_items.json}
  prepare:
    type: code
    outputs: [run_items.json]
`,
      revision: { id: 'revision-1' },
      workflow: {
        key: 'target',
        label: 'Target',
        intake: { modes: [] },
        nodes: [
          {
            key: 'prepare',
            label: '准备条目',
            capability: '',
            after: [],
            inputs: [],
            outputs: ['run_items.json'],
          },
        ],
        edges: [],
      },
    } as never)
    vi.mocked(fetchSharedResourceRunConfirmation).mockResolvedValue({
      nodes: [],
      resources: [],
    })
    mockSettings.mockReturnValue({ data: settingsSnapshot } as never)
    mockApi.mockImplementation((path, init) => {
      if (String(path).endsWith('/materials')) {
        return Promise.resolve({
          materials: [
            {
              id: 'manifest-material-id',
              filename: 'package-7-share-1.json',
              content_type: 'application/json',
              status: 'ready',
            },
          ],
        } as never)
      }
      if (
        String(path).endsWith('/settings/nodes') &&
        init?.method === 'PATCH'
      ) {
        return Promise.resolve({
          settings: {
            nodeConfig: { prepare: { variant_count: 4 } },
            nodeConfigSchemas: settingsSnapshot.settings.nodeConfigSchemas,
          },
        } as never)
      }
      return Promise.reject(new Error(`Unexpected API call: ${String(path)}`))
    })
    mockProvenance.mockResolvedValue({
      provenances: [
        {
          id: 'provenance-1',
          material_id: 'manifest-material-id',
          workspace_id: 'target',
          source_kind: 'package_share_manifest',
          source_workspace_id: 'source',
          source_id: 'share-1',
          source_version: '1',
          source_hash: 'hash-1',
          operation_id: 'share-1',
          details: { source_package_id: 7 },
          created_at: '2026-11-29T00:00:00Z',
        },
      ],
    } as never)
    mockCreate.mockResolvedValue({
      run: { id: 'run-expanded' },
      batch: { run_id: 'run-expanded', status: 'planning' },
    } as never)
  })

  it('requires saved schema config, then submits one shared package and announces preparation', async () => {
    const onClose = vi.fn()
    render(
      <TestQueryProvider>
        <WorkspaceRunDialog open onClose={onClose} workspaceId="target" />
      </TestQueryProvider>
    )

    const radio = await screen.findByRole('radio', {
      name: '来源 source 发布包 7',
    })
    await waitFor(() => expect(radio).toBeChecked())
    expect(screen.getByText('运行配置 · 准备条目')).toBeInTheDocument()
    expect(screen.queryByRole('tab')).not.toBeInTheDocument()
    expect(screen.queryByText('manifest-material-id')).not.toBeInTheDocument()

    const count = screen.getByRole('spinbutton', { name: 'variant_count' })
    fireEvent.change(count, { target: { value: '4' } })
    const create = screen.getByRole('button', { name: '创建运行' })
    expect(create).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '保存配置' }))
    await waitFor(() =>
      expect(mockApi).toHaveBeenCalledWith(
        '/api/workspaces/target/settings/nodes',
        expect.objectContaining({ method: 'PATCH' })
      )
    )
    await waitFor(() => expect(create).toBeEnabled())
    fireEvent.click(create)

    await waitFor(() =>
      expect(mockCreate).toHaveBeenCalledWith('target', {
        items: [{ type: 'material', material_id: 'manifest-material-id' }],
      })
    )
    expect(useTaskCenterStore.getState().acceptedNotice).toEqual({
      workspaceId: 'target',
      itemsTotal: 0,
      runId: 'run-expanded',
      preparing: true,
    })
    expect(onClose).toHaveBeenCalledOnce()
  })
})
