import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { WorkspaceRunDialog } from './WorkspaceRunDialog'
import { api, createRunAsync, fetchActiveWorkflowRevision } from '../api'
import { fetchSharedResourceRunConfirmation } from '../api/sharedResources'
import {
  fetchPackageShareProvenance,
  fetchRunExpansionRuntime,
} from '../api/runExpansionApi'
import { useWorkspaceSettingsQuery } from '../hooks/useWorkspaceSettingsQuery'
import { useTaskCenterStore } from '../stores/taskCenterStore'
import { useSettingStore } from '../stores/settingStore'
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
  fetchRunExpansionRuntime: vi.fn(),
}))
vi.mock('../hooks/useWorkspaceSettingsQuery', () => ({
  useWorkspaceSettingsQuery: vi.fn(),
}))

const mockApi = vi.mocked(api)
const mockCreate = vi.mocked(createRunAsync)
const mockRevision = vi.mocked(fetchActiveWorkflowRevision)
const mockProvenance = vi.mocked(fetchPackageShareProvenance)
const mockRuntime = vi.mocked(fetchRunExpansionRuntime)
const mockSettings = vi.mocked(useWorkspaceSettingsQuery)

const settingsSnapshot = {
  workspaceName: 'Target',
  workspaceDescription: '',
  settings: {
    nodeConfig: { prepare: { variant_count: 3, variant_prefix: 'kept' } },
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

const savedSettings = {
  nodeConfig: {
    prepare: { variant_count: 5, variant_prefix: 'server-saved' },
    publish: { retries: 2 },
  },
  nodeConfigSchemas: settingsSnapshot.settings.nodeConfigSchemas,
}

async function renderDirtyConfig() {
  render(
    <TestQueryProvider>
      <WorkspaceRunDialog open onClose={vi.fn()} workspaceId="target" />
    </TestQueryProvider>
  )
  const radio = await screen.findByRole('radio', {
    name: '来源 source 发布包 7',
  })
  await waitFor(() => expect(radio).toBeChecked())
  const count = screen.getByRole('spinbutton', { name: 'variant_count' })
  fireEvent.change(count, { target: { value: '4' } })
  const create = screen.getByRole('button', { name: '创建运行' })
  expect(create).toBeDisabled()
  return { count, create }
}

function mockPatch(patch: () => Promise<unknown>) {
  mockApi.mockImplementation((path, init) => {
    if (String(path).endsWith('/settings/nodes') && init?.method === 'PATCH') {
      return patch() as never
    }
    return Promise.reject(new Error(`Unexpected API call: ${String(path)}`))
  })
}

describe('WorkspaceRunDialog expansion flow', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useTaskCenterStore.setState({ acceptedNotice: null })
    useSettingStore.setState({
      settings: {
        entityType: 'question',
        previewHidden: [],
        nodeConfig: {
          prepare: { variant_count: 3, variant_prefix: 'kept' },
          publish: { retries: 1 },
        },
      },
      originalSettings: {
        entityType: 'question',
        previewHidden: [],
        nodeConfig: {
          prepare: { variant_count: 3, variant_prefix: 'kept' },
          publish: { retries: 1 },
        },
      },
    })
    mockRevision.mockRejectedValue(
      Object.assign(new Error('active revision is admin-only'), { status: 403 })
    )
    mockRuntime.mockResolvedValue({
      run_expansion: { node: 'prepare', artifact: 'run_items.json' },
      node: {
        key: 'prepare',
        label: '准备条目',
        config_schema: settingsSnapshot.settings.nodeConfigSchemas.prepare,
      },
    } as never)
    vi.mocked(fetchSharedResourceRunConfirmation).mockResolvedValue({
      nodes: [],
      resources: [],
    })
    mockSettings.mockReturnValue({ data: settingsSnapshot } as never)
    mockApi.mockImplementation((path, init) => {
      if (String(path).includes('/materials')) {
        return Promise.resolve({
          materials: [
            {
              id: 'manifest-material-id',
              filename: 'package-7-share-1.json',
              content_type: 'application/json',
              status: 'ready',
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
        } as never)
      }
      if (
        String(path).endsWith('/settings/nodes') &&
        init?.method === 'PATCH'
      ) {
        return Promise.resolve({ settings: savedSettings } as never)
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
    const saveCall = mockApi.mock.calls.find(
      ([path, init]) =>
        String(path).endsWith('/settings/nodes') && init?.method === 'PATCH'
    )
    expect(JSON.parse(String(saveCall?.[1]?.body))).toEqual({
      nodeConfig: { prepare: { variant_count: 4, variant_prefix: 'kept' } },
    })
    await waitFor(() => expect(create).toBeEnabled())
    expect(count).toHaveValue(5)
    expect(screen.getByRole('button', { name: '保存配置' })).toBeDisabled()
    expect(screen.queryByText('创建运行前请先保存')).not.toBeInTheDocument()
    expect(useSettingStore.getState().settings.nodeConfig).toEqual(
      savedSettings.nodeConfig
    )
    expect(useSettingStore.getState().settings.nodeConfigSchemas).toEqual(
      savedSettings.nodeConfigSchemas
    )
    expect(useSettingStore.getState().originalSettings?.nodeConfig).toEqual(
      savedSettings.nodeConfig
    )

    fireEvent.change(count, { target: { value: '4' } })
    expect(create).toBeDisabled()
    fireEvent.change(count, { target: { value: '5' } })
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
    expect(mockRuntime).toHaveBeenCalledWith('target')
    expect(mockRevision).not.toHaveBeenCalled()
  })

  it('keeps edits dirty when the save request fails', async () => {
    const { count, create } = await renderDirtyConfig()
    mockPatch(() => Promise.reject(new Error('保存被拒绝')))

    fireEvent.click(screen.getByRole('button', { name: '保存配置' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('保存被拒绝')
    expect(count).toHaveValue(4)
    expect(count).toBeEnabled()
    expect(create).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存配置' })).toBeEnabled()
    expect(screen.getByText('创建运行前请先保存')).toBeInTheDocument()

    fireEvent.change(count, { target: { value: '3' } })
    await waitFor(() => expect(create).toBeEnabled())
    expect(mockCreate).not.toHaveBeenCalled()
  })

  it('does not treat a response without settings as a successful save', async () => {
    const { count, create } = await renderDirtyConfig()
    mockPatch(() => Promise.resolve({}))

    fireEvent.click(screen.getByRole('button', { name: '保存配置' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      '响应缺少 settings'
    )
    expect(count).toHaveValue(4)
    expect(count).toBeEnabled()
    expect(create).toBeDisabled()
    expect(screen.getByRole('button', { name: '保存配置' })).toBeEnabled()
    expect(screen.getByText('创建运行前请先保存')).toBeInTheDocument()

    fireEvent.change(count, { target: { value: '3' } })
    await waitFor(() => expect(create).toBeEnabled())
    expect(mockCreate).not.toHaveBeenCalled()
  })

  it('waits for settings before mounting config and enabling creation', async () => {
    let ready = false
    mockSettings.mockImplementation(
      () => (ready ? { data: settingsSnapshot } : { isLoading: true }) as never
    )
    const onClose = vi.fn()
    const { rerender } = render(
      <TestQueryProvider>
        <WorkspaceRunDialog open onClose={onClose} workspaceId="target" />
      </TestQueryProvider>
    )
    const radio = await screen.findByRole('radio', {
      name: '来源 source 发布包 7',
    })
    await waitFor(() => expect(radio).toBeChecked())
    const create = screen.getByRole('button', { name: '创建运行' })
    expect(create).toBeDisabled()
    expect(
      screen.queryByRole('spinbutton', { name: 'variant_count' })
    ).toBeNull()

    ready = true
    rerender(
      <TestQueryProvider>
        <WorkspaceRunDialog open onClose={onClose} workspaceId="target" />
      </TestQueryProvider>
    )
    expect(
      await screen.findByRole('spinbutton', { name: 'variant_count' })
    ).toHaveValue(3)
    await waitFor(() => expect(create).toBeEnabled())
  })

  it('shows settings failures and keeps creation disabled', async () => {
    const refetch = vi.fn()
    mockSettings.mockReturnValue({
      error: new Error('settings unavailable'),
      refetch,
    } as never)
    render(
      <TestQueryProvider>
        <WorkspaceRunDialog open onClose={vi.fn()} workspaceId="target" />
      </TestQueryProvider>
    )
    const radio = await screen.findByRole('radio', {
      name: '来源 source 发布包 7',
    })
    await waitFor(() => expect(radio).toBeChecked())
    expect(screen.getByRole('alert')).toHaveTextContent(
      '运行配置读取失败：settings unavailable'
    )
    expect(screen.getByRole('button', { name: '创建运行' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(refetch).toHaveBeenCalledOnce()
  })

  it('loads every materials page before filtering shared packages', async () => {
    mockApi.mockImplementation((path) => {
      const url = String(path)
      if (url.includes('/materials?')) {
        const offset = Number(
          new URLSearchParams(url.slice(url.indexOf('?') + 1)).get('offset')
        )
        return Promise.resolve({
          materials:
            offset === 0
              ? Array.from({ length: 50 }, (_, index) => ({
                  id: `other-${index}`,
                  filename: `other-${index}.txt`,
                  status: 'ready',
                }))
              : [
                  {
                    id: 'manifest-material-id',
                    filename: 'package-7-share-1.json',
                    status: 'ready',
                  },
                ],
          total: 51,
          limit: 50,
          offset,
        } as never)
      }
      return Promise.reject(new Error(`Unexpected API call: ${url}`))
    })
    render(
      <TestQueryProvider>
        <WorkspaceRunDialog open onClose={vi.fn()} workspaceId="target" />
      </TestQueryProvider>
    )
    const radio = await screen.findByRole('radio', {
      name: '来源 source 发布包 7',
    })
    await waitFor(() => expect(radio).toBeChecked())
    expect(mockApi).toHaveBeenCalledWith(
      '/api/workspaces/target/materials?limit=50&offset=0',
      expect.anything()
    )
    expect(mockApi).toHaveBeenCalledWith(
      '/api/workspaces/target/materials?limit=50&offset=50',
      expect.anything()
    )
    expect(mockApi).not.toHaveBeenCalledWith(
      expect.stringContaining('offset=200'),
      expect.anything()
    )
  })
})
