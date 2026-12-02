import type { WorkspaceDag } from '../../api/workspaceReleaseManifest'
import type { WorkflowNodeRecord } from '../../types'

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === 'string')
    : []
}

export function releaseManifestNodes(
  dag: WorkspaceDag | null | undefined
): WorkflowNodeRecord[] {
  return (dag?.nodes ?? []).flatMap((node) => {
    if (typeof node.key !== 'string' || !node.key) return []
    return [
      {
        key: node.key,
        label: typeof node.label === 'string' ? node.label : node.key,
        capability: typeof node.capability === 'string' ? node.capability : '',
        after: stringList(node.after),
        inputs: stringList(node.inputs),
        outputs: stringList(node.outputs),
        ...(typeof node.node_type === 'string'
          ? { node_type: node.node_type }
          : {}),
      },
    ]
  })
}
