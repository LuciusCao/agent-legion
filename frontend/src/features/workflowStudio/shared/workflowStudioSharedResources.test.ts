import yaml from 'js-yaml'
import { describe, expect, it } from 'vitest'
import {
  patchWorkflowNodePythonDependency,
  patchWorkflowNodeSharedResources,
} from './workflowStudioYamlDraft'

describe('workflow shared resource patcher', () => {
  it('只写稳定资源身份，移除最后一个资源时删除声明', () => {
    const original = 'nodes:\n  review:\n    type: code\n    label: 审核\n'
    const next = patchWorkflowNodeSharedResources(original, 'review', [
      'resource-1',
    ])
    const parsed = yaml.load(next) as {
      nodes: { review: Record<string, unknown> }
    }
    expect(parsed.nodes.review.shared_resources).toEqual(['resource-1'])
    expect(parsed.nodes.review).not.toHaveProperty('resource_version')
    expect(parsed.nodes.review).not.toHaveProperty('manifest_hash')

    const removed = patchWorkflowNodeSharedResources(next, 'review', [])
    const empty = yaml.load(removed) as {
      nodes: { review: Record<string, unknown> }
    }
    expect(empty.nodes.review).not.toHaveProperty('shared_resources')
  })

  it('保存并重载纯 Python 依赖声明，普通资源勾选不清除配置', () => {
    const original =
      'nodes:\n  review:\n    type: code\n    shared_resources: [resource-1]\n'
    const configured = patchWorkflowNodePythonDependency(
      original,
      'review',
      'resource-1',
      { root: 'python', imports: ['tiny_lib', 'tiny_dep'] }
    )
    const parsed = yaml.load(configured) as {
      nodes: { review: { shared_resources: unknown[] } }
    }
    expect(parsed.nodes.review.shared_resources).toEqual([
      {
        resource_id: 'resource-1',
        python_dependency: {
          root: 'python',
          imports: ['tiny_lib', 'tiny_dep'],
        },
      },
    ])

    const withData = patchWorkflowNodeSharedResources(configured, 'review', [
      ...parsed.nodes.review.shared_resources,
      'data-resource',
    ] as never[])
    const reloaded = yaml.load(withData) as {
      nodes: { review: { shared_resources: unknown[] } }
    }
    expect(reloaded.nodes.review.shared_resources).toEqual([
      ...parsed.nodes.review.shared_resources,
      'data-resource',
    ])
    expect(
      patchWorkflowNodePythonDependency(withData, 'review', 'resource-1', null)
    ).toContain('shared_resources:\n      - resource-1\n      - data-resource')
  })
})
