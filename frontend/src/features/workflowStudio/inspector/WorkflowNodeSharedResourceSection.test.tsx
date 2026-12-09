import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import yaml from 'js-yaml'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { WorkflowNodeSharedResourceSection } from './WorkflowNodeSharedResourceSection'
import { WorkflowNodePythonDependencyEditor } from './WorkflowNodePythonDependencyEditor'
import { listSharedResources } from '../../../api/sharedResources'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import { useSettingStore } from '../../../stores/settingStore'
import type { WorkflowNodeRecord } from '../../../types'

vi.mock('../../../api/sharedResources', () => ({
  listSharedResources: vi.fn(),
}))
const api = vi.mocked(listSharedResources)
type ResourceListResponse = Awaited<ReturnType<typeof listSharedResources>>
const node = { key: 'prepare' } as WorkflowNodeRecord
const definitionYaml =
  'key: demo\nnodes:\n  prepare:\n    type: code\n    shared_resources: []\n'

function resourceResponse(id: string, name: string) {
  return {
    limit: 1,
    offset: 0,
    total: 1,
    resources: [{ id, name, access_status: 'ready' }],
  } as unknown as Awaited<ReturnType<typeof listSharedResources>>
}

function Navigation() {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      onClick={() => navigate('/workspaces/b/workflow-studio')}
    >
      go-b
    </button>
  )
}

function renderSection(
  setDefinitionYaml = vi.fn(),
  yaml = definitionYaml,
  readOnly = false
) {
  return render(
    <TestQueryProvider>
      <MemoryRouter initialEntries={['/workspaces/a/workflow-studio']}>
        <Navigation />
        <Routes>
          <Route
            path="/workspaces/:workspaceId/workflow-studio"
            element={
              <WorkflowNodeSharedResourceSection
                node={node}
                definitionYaml={yaml}
                setDefinitionYaml={setDefinitionYaml}
                readOnly={readOnly}
              />
            }
          />
        </Routes>
      </MemoryRouter>
    </TestQueryProvider>
  )
}

describe('WorkflowNodeSharedResourceSection route scoping', () => {
  beforeEach(() => {
    api.mockReset()
    useSettingStore.setState({ workspaceId: 'a' })
  })

  it('never shows or writes A resources while B is slow, then uses only B resources', async () => {
    let resolveB: ((value: ResourceListResponse) => void) | undefined
    const pendingB: Promise<ResourceListResponse> = new Promise((resolve) => {
      resolveB = resolve
    })
    api.mockImplementation((workspaceId: string) => {
      if (workspaceId === 'a') {
        return Promise.resolve(resourceResponse('resource-a', '资源 A'))
      }
      return pendingB
    })
    const setDefinitionYaml = vi.fn()
    renderSection(setDefinitionYaml)
    expect(await screen.findByText('资源 A')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'go-b' }))
    expect(await screen.findByText('正在加载资源…')).toBeVisible()
    expect(screen.queryByText('资源 A')).not.toBeInTheDocument()

    resolveB?.(resourceResponse('resource-b', '资源 B'))
    expect(await screen.findByText('资源 B')).toBeVisible()
    expect(screen.queryByText('资源 A')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: '资源 B' }))
    const nextYaml = setDefinitionYaml.mock.calls[
      setDefinitionYaml.mock.calls.length - 1
    ]?.[0] as string
    expect(nextYaml).toContain('resource-b')
    expect(nextYaml).not.toContain('resource-a')
  })

  it('does not leak A resources when B fails to hydrate', async () => {
    api.mockImplementation((workspaceId: string) => {
      if (workspaceId === 'a') {
        return Promise.resolve(resourceResponse('resource-a', '资源 A'))
      }
      return Promise.reject(new Error('B settings unavailable'))
    })
    const setDefinitionYaml = vi.fn()
    renderSection(setDefinitionYaml)
    expect(await screen.findByText('资源 A')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'go-b' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '资源列表加载失败，请稍后重试。'
    )
    expect(screen.queryByText('资源 A')).not.toBeInTheDocument()
    expect(setDefinitionYaml).not.toHaveBeenCalled()
  })
})

describe('WorkflowNodeSharedResourceSection python dependencies', () => {
  beforeEach(() => {
    api.mockReset()
    api.mockResolvedValue(resourceResponse('resource-a', '资源 A'))
  })

  it('reloads dependency fields and saves edits without adding version pins', async () => {
    const yaml = [
      'key: demo',
      'nodes:',
      '  prepare:',
      '    type: code',
      '    shared_resources:',
      '      - resource_id: resource-a',
      '        python_dependency:',
      '          root: python',
      '          imports: [tiny_lib, tiny_dep]',
      '',
    ].join('\n')
    const setDefinitionYaml = vi.fn()
    renderSection(setDefinitionYaml, yaml)

    const root = await screen.findByDisplayValue('python')
    expect(screen.getByDisplayValue('tiny_lib, tiny_dep')).toBeVisible()
    fireEvent.change(root, { target: { value: 'vendor' } })
    const nextYaml = setDefinitionYaml.mock.calls[
      setDefinitionYaml.mock.calls.length - 1
    ]?.[0] as string
    expect(nextYaml).toContain('root: vendor')
    expect(nextYaml).toContain('- tiny_lib')
    expect(nextYaml).not.toContain('manifest_hash')
    expect(nextYaml).not.toContain('version:')
  })

  it('keeps dependency configuration read-only for historical revisions', async () => {
    const yaml = [
      'key: demo',
      'nodes:',
      '  prepare:',
      '    type: code',
      '    shared_resources:',
      '      - resource_id: resource-a',
      '        python_dependency:',
      '          root: python',
      '          imports: [tiny_lib]',
      '',
    ].join('\n')
    const setDefinitionYaml = vi.fn()
    renderSection(setDefinitionYaml, yaml, true)

    expect(await screen.findByDisplayValue('python')).toBeDisabled()
    expect(screen.getByDisplayValue('tiny_lib')).toBeDisabled()
    expect(
      screen.getByRole('checkbox', { name: '作为纯 Python 依赖导入' })
    ).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: '资源 A' })).toBeDisabled()
    expect(setDefinitionYaml).not.toHaveBeenCalled()
  })
})

describe('WorkflowNodeSharedResourceSection raw imports editing', () => {
  beforeEach(() => {
    api.mockReset()
    api.mockResolvedValue(resourceResponse('resource-a', '资源 A'))
  })

  it('keeps typed and pasted text intact until blur, then writes matching YAML', async () => {
    const yamlText = [
      'key: demo',
      'nodes:',
      '  prepare:',
      '    type: code',
      '    shared_resources:',
      '      - resource_id: resource-a',
      '        python_dependency:',
      '          root: python',
      '          imports: [tiny_lib]',
      '',
    ].join('\n')
    const setDefinitionYaml = vi.fn()
    renderSection(setDefinitionYaml, yamlText)
    const input = await screen.findByDisplayValue('tiny_lib')

    await userEvent.type(input, ', tiny_dep')
    expect(input).toHaveValue('tiny_lib, tiny_dep')
    await userEvent.type(input, ',  ')
    expect(input).toHaveValue('tiny_lib, tiny_dep,  ')
    expect(setDefinitionYaml).not.toHaveBeenCalled()
    fireEvent.blur(input)
    expect(input).toHaveValue('tiny_lib, tiny_dep,  ')
    let document = yaml.load(
      setDefinitionYaml.mock.calls[setDefinitionYaml.mock.calls.length - 1][0]
    ) as {
      nodes: {
        prepare: {
          shared_resources: {
            python_dependency: { imports: string[] }
          }[]
        }
      }
    }
    expect(
      document.nodes.prepare.shared_resources[0].python_dependency.imports
    ).toEqual(['tiny_lib', 'tiny_dep'])

    fireEvent.paste(input, {
      clipboardData: { getData: () => 'tiny_lib, tiny_dep, tiny_extra' },
    })
    fireEvent.input(input, {
      target: { value: 'tiny_lib, tiny_dep, tiny_extra' },
    })
    expect(input).toHaveValue('tiny_lib, tiny_dep, tiny_extra')
    fireEvent.blur(input)
    document = yaml.load(
      setDefinitionYaml.mock.calls[setDefinitionYaml.mock.calls.length - 1][0]
    ) as typeof document
    expect(
      document.nodes.prepare.shared_resources[0].python_dependency.imports
    ).toEqual(['tiny_lib', 'tiny_dep', 'tiny_extra'])
  })
})

describe('WorkflowNodePythonDependencyEditor controlled updates', () => {
  it('preserves its own blur echo but synchronizes external YAML edits', async () => {
    const onChange = vi.fn()
    const { rerender } = render(
      <WorkflowNodePythonDependencyEditor
        resourceId="resource-a"
        dependency={{ root: 'python', imports: ['tiny_lib'] }}
        onChange={onChange}
      />
    )
    const input = screen.getByDisplayValue('tiny_lib')
    await userEvent.type(input, ', tiny_dep,  ')
    fireEvent.blur(input)
    expect(onChange).toHaveBeenLastCalledWith('resource-a', {
      root: 'python',
      imports: ['tiny_lib', 'tiny_dep'],
    })

    rerender(
      <WorkflowNodePythonDependencyEditor
        resourceId="resource-a"
        dependency={{ root: 'python', imports: ['tiny_lib', 'tiny_dep'] }}
        onChange={onChange}
      />
    )
    expect(input).toHaveValue('tiny_lib, tiny_dep,  ')

    rerender(
      <WorkflowNodePythonDependencyEditor
        resourceId="resource-a"
        dependency={{ root: 'python', imports: ['tiny_dep', 'tiny_extra'] }}
        onChange={onChange}
      />
    )
    expect(input).toHaveValue('tiny_dep, tiny_extra')
    fireEvent.blur(input)
    expect(onChange).toHaveBeenLastCalledWith('resource-a', {
      root: 'python',
      imports: ['tiny_dep', 'tiny_extra'],
    })
  })
})
