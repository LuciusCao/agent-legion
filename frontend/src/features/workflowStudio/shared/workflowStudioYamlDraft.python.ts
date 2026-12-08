import {
  dumpWorkflowYaml,
  parseWorkflowYaml,
} from './workflowStudioYamlDraft.parse'
import type { WorkflowYamlSharedResource } from './workflowStudioYamlDraft.parse'

export function patchWorkflowNodeSharedResources(
  rawYaml: string,
  nodeKey: string,
  resources: WorkflowYamlSharedResource[]
): string {
  const draft = parseWorkflowYaml(rawYaml)
  const node = draft.nodes?.[nodeKey]
  if (!node) throw new Error(`Node ${nodeKey} not found`)
  if (resources.length === 0) {
    delete node.shared_resources
  } else {
    node.shared_resources = resources
  }
  return dumpWorkflowYaml(draft)
}

export function patchWorkflowNodePythonDependency(
  rawYaml: string,
  nodeKey: string,
  resourceId: string,
  dependency: { root: string; imports: string[] } | null
): string {
  const draft = parseWorkflowYaml(rawYaml)
  const node = draft.nodes?.[nodeKey]
  if (!node) throw new Error(`Node ${nodeKey} not found`)
  node.shared_resources = (node.shared_resources ?? []).map((item) => {
    const id = typeof item === 'string' ? item : item.resource_id
    if (id !== resourceId) return item
    return dependency === null
      ? resourceId
      : { resource_id: resourceId, python_dependency: dependency }
  })
  return dumpWorkflowYaml(draft)
}
